"""Cupons: leitura da página da SEFAZ salva (Ctrl+S) e lançamento com itens.

Formato comum de um "cupom lido" (vale também para o arquivo .json que o
Claude gera ao ler a foto de um pedido sem QR):

    {
      "origem": "sefaz" | "foto",
      "tipo_documento": "nfce" | "pedido" | "outro",
      "chave": "44 dígitos" | null,
      "emitente": {"nome": "...", "cnpj": "só dígitos" | null, "cidade": "...", "uf": "ES"},
      "numero": "379430", "serie": "13", "emissao": "2026-10-21T16:45:12",
      "itens": [{"descricao": "PAO FRANCES KG", "codigo": "4", "quantidade_milesimos": 172,
                 "unidade": "KG", "preco_unitario_centavos": 2390,
                 "valor_total_centavos": 411, "desconto_centavos": 0}],
      "valor_total_centavos": 2917,   # soma bruta dos itens
      "desconto_centavos": 0,
      "valor_pagar_centavos": 2917
    }
"""
from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from datetime import date, datetime
from decimal import Decimal

from . import transacoes as svc
from .transacoes import NovaTransacao, RegraViolada


class CupomInvalido(ValueError):
    """O arquivo não é uma página de NFC-e reconhecível."""


# Meios de pagamento da NF-e/NFC-e (tag tPag). "grupo" diz como o app trata:
#   conta  = saiu de uma conta (dinheiro, Pix, débito, boleto...)
#   cartao = fatura de cartão de crédito
#   pontos = NÃO sai da conta: crédito da loja, vale, fidelidade, cashback → redutor
#   ignorar = sem pagamento (ex.: bonificação)
MEIOS_PAGAMENTO: dict[str, tuple[str, str]] = {
    "01": ("Dinheiro", "conta"),
    "02": ("Cheque", "conta"),
    "03": ("Cartão de Crédito", "cartao"),
    "04": ("Cartão de Débito", "conta"),
    "05": ("Crédito Loja", "pontos"),
    "10": ("Vale Alimentação", "pontos"),
    "11": ("Vale Refeição", "pontos"),
    "12": ("Vale Presente", "pontos"),
    "13": ("Vale Combustível", "pontos"),
    "15": ("Boleto Bancário", "conta"),
    "16": ("Depósito Bancário", "conta"),
    "17": ("Pix", "conta"),
    "18": ("Transferência / Carteira Digital", "conta"),
    "19": ("Fidelidade / Cashback / Crédito Virtual", "pontos"),
    "20": ("Pix", "conta"),
    "90": ("Sem pagamento", "ignorar"),
    "99": ("Outros", "conta"),
}


# --------------------------------------------------------------------------- números
def _decimal_br(texto: str) -> Decimal:
    t = (texto or "").replace("\xa0", " ").strip()
    t = re.sub(r"[^\d,.\-]", "", t)
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    return Decimal(t or "0")


def _centavos(texto: str) -> int:
    return int((_decimal_br(texto) * 100).quantize(Decimal("1")))


def _milesimos(texto: str) -> int:
    return int((_decimal_br(texto) * 1000).quantize(Decimal("1")))


def _limpo(texto: str | None) -> str:
    return re.sub(r"\s+", " ", (texto or "").replace("\xa0", " ")).strip()


# --------------------------------------------------------------------------- SEFAZ
def ler_sefaz_html(html: str | bytes) -> dict:
    """Extrai a nota da página de consulta pública da NFC-e (layout nacional do DANFE).

    Testado com a SEFAZ-ES; outros estados que usam o mesmo layout
    (tabela #tabResult, spans txtTit/Rqtd/RUN/RvlUnit) também funcionam.
    """
    from bs4 import BeautifulSoup

    if isinstance(html, bytes):
        html = html.decode("utf-8", errors="replace")
    sopa = BeautifulSoup(html, "html.parser")
    tabela = sopa.find(id="tabResult")
    if tabela is None:
        if "captcha" in html.lower() or "turnstile" in html.lower():
            raise CupomInvalido("A página foi salva antes de resolver o captcha: "
                                "resolva e salve de novo quando a lista de itens aparecer.")
        raise CupomInvalido("Não encontrei a lista de itens. Salve a página da SEFAZ "
                            "com Ctrl+S quando os itens estiverem na tela.")

    itens = []
    for seq, tr in enumerate(tabela.find_all("tr"), start=1):
        nome = tr.find(class_="txtTit")
        if nome is None:
            continue
        def campo(cls: str) -> str:
            el = tr.find(class_=cls)
            if el is None:
                return ""
            forte = el.find("strong")
            if forte:
                forte.extract()
            return _limpo(el.get_text())
        cod = re.search(r"C[óo]digo:\s*([^\s)]+)", campo("RCod") or "")
        valor = tr.find(class_="valor")
        itens.append({
            "seq": seq,
            "descricao": _limpo(nome.get_text()),
            "codigo": cod.group(1) if cod else None,
            "quantidade_milesimos": _milesimos(campo("Rqtd")) or 1000,
            "unidade": campo("RUN").upper() or "UN",
            "preco_unitario_centavos": _centavos(campo("RvlUnit")),
            "valor_total_centavos": _centavos(valor.get_text() if valor else "0"),
            "desconto_centavos": 0,
        })
    if not itens:
        raise CupomInvalido("A lista de itens está vazia.")

    # Totais: cada linha é "rótulo: valor".
    totais: dict[str, str] = {}
    caixa = sopa.find(id="totalNota")
    if caixa is not None:
        for linha in caixa.find_all(id=re.compile("linhaTotal")):
            rot, val = linha.find("label"), linha.find(class_="totalNumb")
            if rot and val:
                totais[_limpo(rot.get_text()).lower()] = _limpo(val.get_text())

    def total(*rotulos: str) -> int | None:
        for chave, val in totais.items():
            if any(r in chave for r in rotulos) and re.search(r"\d", val):
                return _centavos(val)
        return None

    bruto = sum(i["valor_total_centavos"] for i in itens)
    desconto = total("desconto") or 0
    pagar = total("valor a pagar") or (total("valor total") or bruto) - desconto
    # Desconto só no total da nota NÃO é rateado nos itens: o preço de cada item
    # continua o real (bom p/ a aba Preços) e o desconto entra como abatimento da
    # nota no lançamento (ver cupons.lancar). Desconto POR ITEM, quando a nota traz,
    # fica no próprio item.

    # Emitente e dados gerais.
    topo = sopa.find(class_="txtCenter")
    textos = [_limpo(d.get_text()) for d in topo.find_all("div", class_="text")] if topo else []
    nome_emit = _limpo(sopa.find(class_="txtTopo").get_text()) if sopa.find(class_="txtTopo") else ""
    cnpj = next((re.sub(r"\D", "", t) for t in textos if "CNPJ" in t.upper()), None)
    endereco = next((t for t in textos if "CNPJ" not in t.upper()), "")
    partes = [p.strip() for p in endereco.split(",") if p.strip()]
    infos = _limpo(sopa.find(id="infos").get_text(" ")) if sopa.find(id="infos") else _limpo(sopa.get_text(" "))
    num = re.search(r"N[úu]mero:\s*(\d+)", infos)
    serie = re.search(r"S[ée]rie:\s*(\d+)", infos)
    emis = re.search(r"Emiss[ãa]o:\s*(\d{2})/(\d{2})/(\d{4})\s+(\d{2}:\d{2}:\d{2})", infos)
    chave = re.search(r"Chave de acesso:\s*([\d ]{44,60})", infos)

    return {
        "origem": "sefaz",
        "tipo_documento": "nfce",
        "chave": re.sub(r"\D", "", chave.group(1))[:44] if chave else None,
        "emitente": {"nome": nome_emit, "cnpj": cnpj or None,
                     "cidade": partes[-2] if len(partes) >= 2 else None,
                     "uf": partes[-1] if partes else None},
        "numero": num.group(1) if num else None,
        "serie": serie.group(1) if serie else None,
        "emissao": (f"{emis[3]}-{emis[2]}-{emis[1]}T{emis[4]}" if emis else None),
        "itens": itens,
        "valor_total_centavos": bruto,
        "desconto_centavos": desconto,
        "valor_pagar_centavos": pagar,
    }


def desconto_nota_centavos(cupom: dict) -> int:
    """Parte do desconto que NÃO está nos itens (desconto só no total da nota).

    Vira um abatimento da nota no lançamento (igual a pontos/crédito de loja), em vez
    de ser rateada nos itens — assim o preço de cada item continua o real.
    """
    total = int(cupom.get("desconto_centavos") or 0)
    por_item = sum(int(i.get("desconto_centavos") or 0) for i in cupom["itens"])
    return max(total - por_item, 0)


# --------------------------------------------------------------------------- SEFAZ (PDF)
def _texto_pdf(conteudo: bytes) -> str:
    """Extrai o texto de um PDF. PDF de foto/escaneado volta vazio (aí cai no OCR)."""
    import io

    from pypdf import PdfReader
    try:
        leitor = PdfReader(io.BytesIO(conteudo))
        return "\n".join(p.extract_text() or "" for p in leitor.pages)
    except Exception:       # noqa: BLE001  (PDF corrompido/criptografado → trata como sem texto)
        return ""


def parece_sefaz_dfe(texto: str) -> bool:
    """O PDF é a 'Impressão DFe' da SEFAZ (NFC-e em texto), não uma foto escaneada?"""
    t = texto or ""
    return "Dados da NF-e" in t and ("Dados dos Produtos" in t or "Formas de Pagamento" in t)


_RE_ITEM = re.compile(
    r"^\s*(\d+)\s+(.+?)\s+(\d+,\d{3,4})\s+(\S+)\s+(\d{1,3}(?:\.\d{3})*,\d{2})\s*$")
_RE_PGTO = re.compile(r"^\s*(\d{1,2})\s*-\s*(.+?)\s+(\d{1,3}(?:\.\d{3})*,\d{2})\s*$")


def _valor_apos(linhas: list[str], rotulo: str, inicio: int = 0, fim: int | None = None) -> str:
    """Layout vertical do PDF: acha a linha == rótulo e devolve a próxima não-vazia."""
    fim = len(linhas) if fim is None else fim
    for i in range(inicio, min(fim, len(linhas))):
        if linhas[i].strip() == rotulo:
            for j in range(i + 1, min(i + 4, len(linhas))):
                if linhas[j].strip():
                    return linhas[j].strip()
            return ""
    return ""


def _indice(linhas: list[str], *rotulos: str, inicio: int = 0) -> int | None:
    for i in range(inicio, len(linhas)):
        if any(linhas[i].strip() == r for r in rotulos):
            return i
    return None


def ler_sefaz_pdf(conteudo: bytes | str) -> dict:
    """Lê a NFC-e no PDF 'Impressão DFe' da SEFAZ (texto, sem OCR).

    Ganho sobre a página HTML antiga: este PDF TRAZ a forma de pagamento
    (seção 'Formas de Pagamento'), que a consulta pública nunca trouxe. Assim o
    crédito da loja / vale / fidelidade entram sozinhos como redutor (pago_pontos).
    """
    texto = conteudo if isinstance(conteudo, str) else _texto_pdf(conteudo)
    if not parece_sefaz_dfe(texto):
        raise CupomInvalido("Não reconheci este PDF como uma NFC-e da SEFAZ. "
                            "Use a opção 'Imprimir em PDF' na consulta da nota.")
    linhas = texto.splitlines()

    # Onde começam os totais / pagamentos: tudo isso encerra a lista de itens.
    fim_itens = _indice(linhas, "Valor Total dos Produtos", "Formas de Pagamento") or len(linhas)
    cab_itens = _indice(linhas, "Valor(R$)", "Dados dos Produtos e Serviços") or 0

    itens: list[dict] = []
    marcos = [i for i in range(cab_itens, fim_itens) if _RE_ITEM.match(linhas[i])]
    for seq, idx in enumerate(marcos, start=1):
        m = _RE_ITEM.match(linhas[idx])
        bloco_fim = marcos[seq] if seq < len(marcos) else fim_itens
        descricao = _limpo(m.group(2))
        unidade = m.group(4).upper()
        # "PAO DE HOT DOG KG" às vezes repete a unidade no fim do nome; não é erro.
        codigo = _valor_apos(linhas, "Código do Produto", idx, bloco_fim) or None
        if codigo and (len(codigo) > 20 or codigo.lower().startswith("código")):
            codigo = None
        unit = _valor_apos(linhas, "Valor unitário de comercialização", idx, bloco_fim)
        total_item = _centavos(m.group(5))
        qtd = _milesimos(m.group(3)) or 1000
        itens.append({
            "seq": seq,
            "descricao": descricao,
            "codigo": codigo,
            "quantidade_milesimos": qtd,
            "unidade": unidade or "UN",
            "preco_unitario_centavos": _centavos(unit) if unit else (total_item * 1000 // qtd),
            "valor_total_centavos": total_item,
            "desconto_centavos": 0,
        })
    if not itens:
        raise CupomInvalido("Não encontrei os itens no PDF da nota.")

    bruto = sum(i["valor_total_centavos"] for i in itens)
    desconto = _centavos(_valor_apos(linhas, "Valor Total dos Descontos", fim_itens) or "0")
    # Desconto do total não é rateado nos itens (preço real preservado); vira abatimento
    # da nota no lançamento. Ver cupons.lancar.

    # Forma(s) de pagamento — a grande novidade deste formato.
    pagamentos: list[dict] = []
    ini_pg = _indice(linhas, "Formas de Pagamento")
    if ini_pg is not None:
        fim_pg = _indice(linhas, "Troco", "Informações Adicionais", inicio=ini_pg) or len(linhas)
        for i in range(ini_pg, fim_pg):
            mp = _RE_PGTO.match(linhas[i])
            if not mp:
                continue
            cod = mp.group(1).zfill(2)
            rot, grupo = MEIOS_PAGAMENTO.get(cod, (_limpo(mp.group(2)), "conta"))
            pagamentos.append({"codigo": cod, "descricao": rot, "grupo": grupo,
                               "valor_centavos": _centavos(mp.group(3))})

    # Cabeçalho / emitente.
    chave = re.search(r"Dados da NF-e:\s*(\d[\d ]{43,})", texto)
    fim_cab = _indice(linhas, "Emitente", "Dados do Emitente") or 0
    emi_ini = _indice(linhas, "Dados do Emitente") or 0
    emi_fim = _indice(linhas, "Dados do Destinatário", inicio=emi_ini) or len(linhas)
    cnpj = re.search(r"\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}", texto)
    nome_emit = _valor_apos(linhas, "Nome / Razão Social", emi_ini, emi_fim) \
        or _valor_apos(linhas, "Nome / Razão Social")
    municipio = _valor_apos(linhas, "Município", emi_ini, emi_fim)
    cidade = municipio.split(" - ", 1)[1].strip() if " - " in municipio else (municipio or None)
    uf = _valor_apos(linhas, "UF", emi_ini, emi_fim)
    emis = re.search(r"Data de Emiss[ãa]o\s*\n\s*(\d{2})/(\d{2})/(\d{4})\s+(\d{2}:\d{2}:\d{2})", texto)
    total_nota = _valor_apos(linhas, "Valor Total da NFe") or _valor_apos(linhas, "Valor Total da Nota Fiscal")

    return {
        "origem": "sefaz",
        "tipo_documento": "nfce",
        "chave": re.sub(r"\D", "", chave.group(1))[:44] if chave else None,
        "emitente": {"nome": _limpo(nome_emit), "cnpj": re.sub(r"\D", "", cnpj.group(0)) if cnpj else None,
                     "cidade": cidade, "uf": (uf[:2].upper() if uf else None)},
        "numero": _valor_apos(linhas, "Número", 0, fim_cab) or None,
        "serie": _valor_apos(linhas, "Série", 0, fim_cab) or None,
        "emissao": (f"{emis[3]}-{emis[2]}-{emis[1]}T{emis[4]}" if emis else None),
        "itens": itens,
        "valor_total_centavos": bruto,
        "desconto_centavos": desconto,
        "valor_pagar_centavos": _centavos(total_nota) if total_nota else bruto - desconto,
        "pagamentos": pagamentos,
    }


def normalizar_json(dados: dict) -> dict:
    """Valida um cupom vindo de .json (pedido lido da foto) e completa campos."""
    if not isinstance(dados, dict) or not dados.get("itens"):
        raise CupomInvalido("O arquivo .json precisa ter a lista 'itens'.")
    itens = []
    for seq, i in enumerate(dados["itens"], start=1):
        try:
            itens.append({
                "seq": seq, "descricao": _limpo(i["descricao"]), "codigo": i.get("codigo"),
                "quantidade_milesimos": int(i.get("quantidade_milesimos") or 1000),
                "unidade": (i.get("unidade") or "UN").upper(),
                "preco_unitario_centavos": int(i.get("preco_unitario_centavos") or 0),
                "valor_total_centavos": int(i["valor_total_centavos"]),
                "desconto_centavos": int(i.get("desconto_centavos") or 0),
            })
        except (KeyError, TypeError, ValueError) as e:
            raise CupomInvalido(f"Item {seq} incompleto: {e}") from e
    bruto = sum(i["valor_total_centavos"] for i in itens)
    # Desconto por item (quando a foto traz) fica no item; um desconto só no total
    # NÃO é rateado — vira abatimento da nota no lançamento. O desconto da nota é, no
    # mínimo, a soma dos descontos de item.
    desconto_itens = sum(i["desconto_centavos"] for i in itens)
    desconto = max(int(dados.get("desconto_centavos") or 0), desconto_itens)
    emit = dados.get("emitente") or {}
    return {
        "origem": dados.get("origem") or "foto",
        "tipo_documento": dados.get("tipo_documento") or "pedido",
        "chave": dados.get("chave"),
        "emitente": {"nome": emit.get("nome") or "", "cnpj": re.sub(r"\D", "", emit.get("cnpj") or "") or None,
                     "cidade": emit.get("cidade"), "uf": emit.get("uf")},
        "numero": dados.get("numero"), "serie": dados.get("serie"), "emissao": dados.get("emissao"),
        "itens": itens,
        "valor_total_centavos": bruto,
        "desconto_centavos": desconto,
        "valor_pagar_centavos": int(dados.get("valor_pagar_centavos") or bruto - desconto),
    }


def ler_arquivo(nome: str, conteudo: bytes, *,
                api_key: str | None = None, modelo: str | None = None) -> dict:
    if nome.lower().endswith(".json"):
        try:
            return normalizar_json(json.loads(conteudo.decode("utf-8")))
        except json.JSONDecodeError as e:
            raise CupomInvalido(f"JSON inválido: {e}") from e
    if nome.lower().endswith(".pdf"):
        # PDF da SEFAZ ("Impressão DFe") é texto → leitura limpa, sem OCR, e TRAZ o
        # pagamento. Se for um PDF de foto/escaneado, não tem texto → cai na foto.
        texto = _texto_pdf(conteudo)
        if parece_sefaz_dfe(texto):
            return ler_sefaz_pdf(texto)
    from . import cupom_ocr        # importado aqui para não puxar o OCR no uso comum
    if cupom_ocr.suporta(nome):    # foto ou PDF-imagem do cupom (supermercado, Frescor...)
        if api_key:
            # Chave ligada: leitura por IA (lê nome E números do cupom difícil). Os erros
            # dela são claros (chave/modelo/rede), então deixamos aparecer em vez de cair
            # no OCR local, que é justamente o que não dava conta do cupom grande.
            from . import cupom_ia
            return cupom_ia.ler(nome, conteudo, api_key, modelo)
        return cupom_ocr.ler(nome, conteudo)   # sem chave: OCR local, grátis e offline
    return ler_sefaz_html(conteudo)


# --------------------------------------------------------------------------- conferência
def conferir(cupom: dict) -> dict:
    """Controle de qualidade: itens − descontos devem bater com o valor a pagar.

    Desconto por item sai do próprio item; desconto só no total da nota entra aqui como
    abatimento (não rateado nos itens, p/ preservar o preço real de cada produto)."""
    liquido = sum(i["valor_total_centavos"] - i["desconto_centavos"] for i in cupom["itens"])
    desc_nota = desconto_nota_centavos(cupom)
    diferenca = cupom["valor_pagar_centavos"] - (liquido - desc_nota)
    return {"liquido_itens": liquido, "desconto_nota": desc_nota,
            "valor_pagar": cupom["valor_pagar_centavos"],
            "diferenca": diferenca, "confere": diferenca == 0}


def ja_lancado(con: sqlite3.Connection, cupom: dict) -> dict | None:
    if not cupom.get("chave"):
        return None
    # Lançado = a transação ainda existe (apagar em Transações libera o cupom),
    # ou o cupom entrou só para o histórico de preços (status 'revisado').
    r = con.execute("""SELECT d.id, d.status, t.id AS transacao_id,
                              COALESCE(t.data, substr(d.data_emissao, 1, 10)) AS data,
                              (d.status = 'revisado') AS so_precos
                       FROM documento d LEFT JOIN transacao t ON t.documento_id = d.id
                       WHERE d.chave_nfce = ? AND (t.id IS NOT NULL OR d.status = 'revisado')""",
                    (cupom["chave"],)).fetchone()
    return dict(r) if r else None


def pagamento_sugerido(con: sqlite3.Connection, cupom: dict) -> dict | None:
    """A página da SEFAZ não traz a forma de pagamento: sugere a última usada nesta loja."""
    cnpj = (cupom.get("emitente") or {}).get("cnpj")
    if not cnpj:
        return None
    r = con.execute("""SELECT t.conta_id, t.cartao_id FROM transacao t
                       JOIN estabelecimento e ON e.id = t.estabelecimento_id
                       WHERE e.cnpj = ? ORDER BY t.data DESC, t.id DESC LIMIT 1""", (cnpj,)).fetchone()
    return dict(r) if r else None


def sugerir_categorias(con: sqlite3.Connection, cupom: dict) -> None:
    """Preenche categoria_sugerida em cada item, aprendendo com os lançamentos anteriores.

    Ordem: mesmo código na mesma loja → mesma descrição em qualquer loja →
    categoria mais usada nessa loja → vazio (você escolhe na revisão).
    """
    cnpj = (cupom.get("emitente") or {}).get("cnpj")
    loja = con.execute("SELECT id FROM estabelecimento WHERE cnpj = ?", (cnpj,)).fetchone() if cnpj else None
    padrao_loja = None
    if loja:
        r = con.execute("""SELECT i.categoria_id, COUNT(*) n FROM item i JOIN documento d ON d.id = i.documento_id
                           WHERE d.estabelecimento_id = ? AND i.categoria_id IS NOT NULL
                           GROUP BY 1 ORDER BY n DESC LIMIT 1""", (loja["id"],)).fetchone() \
            or con.execute("""SELECT categoria_id, COUNT(*) n FROM transacao WHERE estabelecimento_id = ?
                              AND categoria_id IS NOT NULL GROUP BY 1 ORDER BY n DESC LIMIT 1""",
                           (loja["id"],)).fetchone()
        padrao_loja = r[0] if r else None
    for i in cupom["itens"]:
        sug = None
        if loja and i.get("codigo"):
            # Categoria MAIS FREQUENTE desse código nessa loja (voto da maioria), com empate
            # desfeito pelo mais recente. Antes era só "a última vez" — um lançamento errado
            # isolado já virava sugestão; por maioria, um tropeço solitário não contamina.
            r = con.execute("""SELECT i.categoria_id FROM item i JOIN documento d ON d.id = i.documento_id
                               WHERE d.estabelecimento_id = ? AND ltrim(i.codigo, '0') = ltrim(?, '0')
                                 AND i.categoria_id IS NOT NULL
                               GROUP BY i.categoria_id
                               ORDER BY COUNT(*) DESC, MAX(i.id) DESC LIMIT 1""",
                            (loja["id"], i["codigo"])).fetchone()
            sug = r[0] if r else None
        if sug is None:
            r = con.execute("""SELECT categoria_id FROM item WHERE upper(descricao_lida) = upper(?)
                               AND categoria_id IS NOT NULL
                               GROUP BY categoria_id
                               ORDER BY COUNT(*) DESC, MAX(id) DESC LIMIT 1""",
                            (i["descricao"],)).fetchone()
            sug = r[0] if r else None
        i["categoria_sugerida"] = sug or padrao_loja
        # Nome usual: mesmo código na mesma loja costuma ser o mesmo produto. Se já comprei esse
        # código antes com um nome diferente, sugiro o nome mais usado (a pessoa aplica se quiser).
        i["nome_sugerido"] = None
        if loja and i.get("codigo"):
            rn = con.execute(
                """SELECT i.descricao_lida, COUNT(*) n FROM item i JOIN documento d ON d.id = i.documento_id
                   WHERE d.estabelecimento_id = ? AND ltrim(i.codigo, '0') = ltrim(?, '0')
                     AND i.descricao_lida IS NOT NULL AND trim(i.descricao_lida) <> ''
                   GROUP BY i.descricao_lida ORDER BY n DESC, MAX(i.id) DESC LIMIT 1""",
                (loja["id"], i["codigo"])).fetchone()
            usual = rn["descricao_lida"] if rn else None
            if usual and usual.strip().upper() != (i["descricao"] or "").strip().upper():
                i["nome_sugerido"] = usual


def pagamento_detectado(cupom: dict) -> dict | None:
    """Resume a forma de pagamento LIDA no cupom (só o PDF novo da SEFAZ traz isso).

    Separa o que saiu da conta/cartão do que é redutor (crédito loja, vale, fidelidade).
    A tela usa isso para já preencher 'Pago com' (pelo tipo) e o campo 🎁, e para
    pular a pergunta de confirmação — afinal, aqui o pagamento veio da própria nota.
    """
    pags = cupom.get("pagamentos")
    if not pags:
        return None
    pontos = sum(p["valor_centavos"] for p in pags if p["grupo"] == "pontos")
    reais = [p for p in pags if p["grupo"] in ("conta", "cartao")]
    tipo = "cartao" if any(p["grupo"] == "cartao" for p in reais) else "conta"
    descricao = " + ".join(dict.fromkeys(p["descricao"] for p in reais)) or None
    return {
        "linhas": pags,
        "pago_pontos_centavos": pontos,
        "tipo": tipo,                       # 'conta' ou 'cartao' p/ pré-selecionar "Pago com"
        "descricao": descricao,             # ex.: "Cartão de Débito"
        "valor_reais_centavos": sum(p["valor_centavos"] for p in reais),
    }


def preparar(con: sqlite3.Connection, cupom: dict) -> dict:
    """O que a tela de revisão recebe: cupom + conferência + duplicidade + sugestões."""
    sugerir_categorias(con, cupom)
    conf = conferir(cupom)
    return {"cupom": cupom, "conferencia": conf, "ja_lancado": ja_lancado(con, cupom),
            "pagamento_sugerido": pagamento_sugerido(con, cupom),
            "pagamento_detectado": pagamento_detectado(cupom),
            "despesa_parecida": despesa_parecida(con, cupom, conf["valor_pagar"])}


def despesa_parecida(con: sqlite3.Connection, cupom: dict, valor: int) -> dict | None:
    """Despesa já no app (ex.: veio do Mobills) com o mesmo valor, até 3 dias da emissão.

    Se existe, o cupom provavelmente deve entrar só para o histórico de preços."""
    if not cupom.get("emissao") or not valor:
        return None
    dia = cupom["emissao"][:10]
    r = con.execute(
        """SELECT t.id, t.descricao, t.data, t.valor_centavos, COALESCE(co.nome, ca.nome) AS onde
           FROM transacao t LEFT JOIN conta co ON co.id = t.conta_id LEFT JOIN cartao ca ON ca.id = t.cartao_id
           WHERE t.tipo IN ('despesa', 'despesa_cartao') AND t.documento_id IS NULL
             AND t.valor_centavos = ? AND t.data BETWEEN date(?, '-3 days') AND date(?, '+3 days')
           ORDER BY abs(julianday(t.data) - julianday(?)) LIMIT 1""",
        (valor, dia, dia, dia)).fetchone()
    return dict(r) if r else None


# --------------------------------------------------------------------------- lançamento
def _estabelecimento(con: sqlite3.Connection, emit: dict) -> int | None:
    nome = _limpo(emit.get("nome"))
    if not nome:
        return None
    cnpj = emit.get("cnpj")
    if cnpj:
        r = con.execute("SELECT id FROM estabelecimento WHERE cnpj = ?", (cnpj,)).fetchone()
    else:
        r = con.execute("SELECT id FROM estabelecimento WHERE cnpj IS NULL AND upper(nome) = upper(?)",
                        (nome,)).fetchone()
    if r:
        return r["id"]
    return con.execute("INSERT INTO estabelecimento (cnpj, nome, cidade, uf) VALUES (?, ?, ?, ?)",
                       (cnpj, nome, emit.get("cidade"), emit.get("uf"))).lastrowid


def lancar(con: sqlite3.Connection, cupom: dict, *, conta_id: int | None = None,
           cartao_id: int | None = None, data: date | None = None, descricao: str | None = None,
           categorias: dict[int, int] | None = None, arquivo: str = "",
           pago_pontos_centavos: int = 0, so_precos: bool = False) -> dict:
    """Grava documento + transação (despesa ou despesa_cartao) + itens com categoria.

    categorias: {seq do item: categoria_id}. Item sem categoria fica com a categoria
    mais frequente da compra.

    so_precos: cupom antigo cuja despesa já está no app (veio do Mobills). Grava só o
    documento e os itens, para o histórico de preços; não cria transação.

    pago_pontos_centavos: parte do cupom quitada com pontos de fidelidade (Stix, etc.),
    que NÃO sai de nenhuma conta. É um redutor da despesa (mesma ideia do cashback):
    a despesa lançada = valor do cupom − pontos, para o saldo e a conciliação baterem
    com o que realmente saiu da conta. Os preços dos itens ficam intactos.
    """
    if not so_precos and bool(conta_id) == bool(cartao_id):
        raise RegraViolada("Escolha uma conta OU um cartão para pagar o cupom")
    if ja_lancado(con, cupom):
        raise RegraViolada("Este cupom já foi lançado (mesma chave de acesso)")
    categorias = categorias or {}
    itens = cupom["itens"]
    for i in itens:
        i["categoria_id"] = categorias.get(i["seq"]) or i.get("categoria_sugerida")
    # Mesmo produto repetido no cupom (ex.: dois pacotes pesados) herda a categoria do irmão.
    por_produto = {(i.get("codigo") or i["descricao"]): i["categoria_id"] for i in itens if i["categoria_id"]}
    for i in itens:
        i["categoria_id"] = i["categoria_id"] or por_produto.get(i.get("codigo") or i["descricao"])
    usadas = Counter(i["categoria_id"] for i in itens if i["categoria_id"])
    principal = usadas.most_common(1)[0][0] if usadas else None
    for i in itens:
        i["categoria_id"] = i["categoria_id"] or principal
    if principal is None:
        raise RegraViolada("Escolha a categoria de pelo menos um item")

    # Preço real de cada item (com o desconto DO ITEM, quando a nota traz). O desconto
    # que vem só no total da nota NÃO é rateado nos itens: entra como abatimento da nota,
    # igual aos pontos/crédito de loja. Assim o histórico de preços fica correto.
    valor = sum(i["valor_total_centavos"] - i["desconto_centavos"] for i in itens)
    if valor <= 0:
        raise RegraViolada("O valor líquido do cupom precisa ser maior que zero")
    desc_nota = desconto_nota_centavos(cupom)   # desconto só do total (não dos itens)
    if desc_nota >= valor:
        raise RegraViolada("O desconto da nota não pode ser maior que o valor dos itens")
    valor_pagar = valor - desc_nota             # total da nota a pagar (antes dos pontos)
    pontos = pago_pontos_centavos or 0
    if pontos < 0:
        raise RegraViolada("Os pontos de fidelidade não podem ser negativos")
    if pontos >= valor_pagar:
        raise RegraViolada("Os pontos não podem cobrir o valor todo do cupom "
                           "(precisa sobrar algum valor em dinheiro)")
    cupom["pago_pontos_centavos"] = pontos      # fica registrado no leitura_json
    valor_dinheiro = valor_pagar - pontos       # o que de fato sai da conta/cartão
    if data is None:
        data = (datetime.fromisoformat(cupom["emissao"]).date() if cupom.get("emissao") else date.today())
    emit = cupom.get("emitente") or {}

    with con:
        if cupom.get("chave"):
            # Documento órfão (a transação foi apagada): sai para o cupom poder entrar de novo.
            con.execute("DELETE FROM documento WHERE chave_nfce = ? AND status <> 'revisado' AND NOT EXISTS "
                        "(SELECT 1 FROM transacao t WHERE t.documento_id = documento.id)", (cupom["chave"],))
        loja = _estabelecimento(con, emit)
        doc = con.execute(
            "INSERT INTO documento (tipo, arquivo, chave_nfce, estabelecimento_id, data_emissao, "
            "valor_total_centavos, status, leitura_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (cupom.get("tipo_documento") or "outro", arquivo or "(sem arquivo)", cupom.get("chave"),
             loja, data.isoformat() if so_precos else cupom.get("emissao"), valor_pagar,
             "revisado" if so_precos else "lancado", json.dumps(cupom, ensure_ascii=False))).lastrowid
    ids = [None] if so_precos else svc.criar(con, NovaTransacao(
        tipo="despesa_cartao" if cartao_id else "despesa",
        descricao=descricao or _limpo(emit.get("nome")) or "Cupom",
        valor_centavos=valor_dinheiro, data=data, conta_id=conta_id, cartao_id=cartao_id,
        categoria_id=principal if len(usadas) <= 1 else None,
        estabelecimento_id=loja, documento_id=doc))
    with con:
        con.executemany(
            "INSERT INTO item (transacao_id, documento_id, seq, codigo, descricao_lida, "
            "quantidade_milesimos, unidade, preco_unitario_centavos, desconto_centavos, "
            "valor_total_centavos, categoria_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(ids[0], doc, i["seq"], i.get("codigo"), i["descricao"], i["quantidade_milesimos"],
              i["unidade"], i["preco_unitario_centavos"], i["desconto_centavos"],
              i["valor_total_centavos"], i["categoria_id"]) for i in itens])
    return {"documento_id": doc, "transacao_id": ids[0], "valor_centavos": valor_dinheiro,
            "valor_documento_centavos": valor_pagar, "valor_itens_centavos": valor,
            "desconto_nota_centavos": desc_nota, "pago_pontos_centavos": pontos,
            "itens": len(itens), "categorias": len(usadas), "so_precos": so_precos}
