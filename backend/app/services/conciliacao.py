"""Conciliação bancária: lê um extrato OFX e cruza com os lançamentos da conta.

Classifica cada linha do extrato e cada lançamento em quatro baldes:
- casado: bate data (± tolerância) e valor exato;
- divergência: valor próximo (provável mesmo lançamento, revisar);
- só no banco: veio no extrato mas não está lançado;
- só no app: está lançado mas não apareceu no extrato.

O efeito de cada lançamento no saldo da conta usa a MESMA conta do resto do app
(transacoes.EFEITO_SQL), então o sinal bate com o do extrato (negativo = saiu).
"""
from __future__ import annotations

import re
import sqlite3
import unicodedata
from collections import Counter
from datetime import date
from pathlib import Path

from . import extrato_pdf
from . import transacoes as tx
from .transacoes import EFEITO_SQL

# Tipos que mexem no saldo de uma conta (e por isso aparecem no extrato bancário).
# Cartão (despesa_cartao/credito_cartao) não entra: só o pagamento da fatura sai da conta.
_TIPOS_CONTA = ("receita", "despesa", "pagamento_fatura", "transferencia", "ajuste")


class OFXInvalido(ValueError):
    """Arquivo que não dá para ler como extrato OFX (vira HTTP 422)."""


def _tag(bloco: str, nome: str) -> str:
    m = re.search(rf"<{nome}>([^<\r\n]*)", bloco, re.I)
    return m.group(1).strip() if m else ""


def ler_ofx(conteudo: bytes) -> list[dict]:
    """Extrai as transações (STMTTRN) do OFX. Valor em centavos, com sinal."""
    texto = conteudo.decode("latin-1", errors="replace")
    blocos = re.findall(r"<STMTTRN>(.*?)</STMTTRN>", texto, re.S | re.I)
    if not blocos:
        raise OFXInvalido("Não encontrei lançamentos (STMTTRN) no arquivo. "
                          "Confira se é um extrato exportado em OFX.")
    linhas: list[dict] = []
    vistos: set[str] = set()
    for i, b in enumerate(blocos):
        dt = _tag(b, "DTPOSTED")[:8]
        valor = _tag(b, "TRNAMT").replace(",", ".")
        if len(dt) != 8 or not valor:
            continue
        try:
            d = date(int(dt[:4]), int(dt[4:6]), int(dt[6:8]))
            centavos = round(float(valor) * 100)
        except ValueError:
            continue
        fitid = _tag(b, "FITID") or f"linha{i}"
        if fitid in vistos:      # mesmo lançamento em dois arquivos (períodos sobrepostos)
            continue
        vistos.add(fitid)
        descricao = _tag(b, "MEMO") or _tag(b, "NAME") or "(sem descrição)"
        linhas.append({"fitid": fitid, "data": d.isoformat(),
                       "valor_centavos": centavos, "descricao": descricao})
    if not linhas:
        raise OFXInvalido("O arquivo parece OFX, mas nenhuma linha tinha data e valor válidos.")
    return linhas


def _periodo_ofx(conteudo: bytes) -> tuple[str, str] | None:
    """Período do extrato OFX, de <DTSTART>/<DTEND>, em ISO. None se não houver os dois."""
    texto = conteudo.decode("latin-1", errors="replace")
    ini = re.search(r"<DTSTART>\s*(\d{8})", texto, re.I)
    fim = re.search(r"<DTEND>\s*(\d{8})", texto, re.I)
    if not ini or not fim:
        return None
    try:
        a, b = ini.group(1), fim.group(1)
        return (f"{a[:4]}-{a[4:6]}-{a[6:8]}", f"{b[:4]}-{b[4:6]}-{b[6:8]}")
    except (ValueError, IndexError):
        return None


def ler_extratos(arquivos: list[tuple[str, bytes]]) -> tuple[list[dict], tuple[str, str] | None]:
    """Lê vários extratos (.ofx ou .pdf), junta as linhas e devolve também o período.

    A conciliação trata OFX e PDF do mesmo jeito: cada arquivo vira a mesma lista de
    linhas {fitid, data, valor_centavos, descricao}. Períodos sobrepostos (o mesmo
    lançamento em dois arquivos) não duplicam, porque o fitid se repete. O período (o menor
    início e o maior fim entre os arquivos que o declaram) delimita o balde "Só no app".
    """
    linhas: list[dict] = []
    vistos: set[str] = set()
    inis: list[str] = []
    fins: list[str] = []
    for nome, conteudo in arquivos:
        if Path(nome).suffix.lower() == ".pdf":
            try:
                parciais, per = extrato_pdf.ler_com_periodo(conteudo)
            except extrato_pdf.ExtratoInvalido as e:
                raise OFXInvalido(str(e)) from e
        else:
            parciais = ler_ofx(conteudo)
            per = _periodo_ofx(conteudo)
        if per:
            inis.append(per[0])
            fins.append(per[1])
        for linha in parciais:
            if linha["fitid"] in vistos:
                continue
            vistos.add(linha["fitid"])
            linhas.append(linha)
    if not linhas:
        raise OFXInvalido("Nenhum lançamento com data e valor foi encontrado nos arquivos.")
    periodo = (min(inis), max(fins)) if inis and fins else None
    return linhas, periodo


def _dias(a: str, b: str) -> int:
    return abs((date.fromisoformat(a) - date.fromisoformat(b)).days)


def conciliar(con: sqlite3.Connection, conta_id: int, linhas: list[dict],
              tolerancia_dias: int = 3, periodo: tuple[str, str] | None = None) -> dict:
    """Cruza as linhas do extrato com os lançamentos da conta no período do extrato.

    periodo: (data_inicial, data_final) ISO declarado pelo extrato (ex.: o Itaú imprime
    "Período de visualização"). É ELE que delimita o balde "Só no app": fora da janela do
    extrato não dá para saber se o lançamento bateu, então não pode virar falso "só no app".
    Sem periodo, usa-se o intervalo das próprias datas do extrato. A tolerância só folga o
    CASAMENTO (um lançamento pode aparecer uns dias deslocado), não o recorte do período.
    """
    if not linhas:
        raise OFXInvalido("Extrato sem linhas para conciliar.")
    datas = [l["data"] for l in linhas]
    tx_ini, tx_fim = min(datas), max(datas)
    rep_ini, rep_fim = periodo if periodo else (tx_ini, tx_fim)
    # Candidatos a casar: a janela do período (ou das datas do extrato) + tolerância, de modo
    # a alcançar um lançamento do app uns dias fora da borda. O recorte do "só no app", abaixo,
    # continua restrito ao período — a folga é só para casar, não para acusar.
    cand_ini, cand_fim = min(rep_ini, tx_ini), max(rep_fim, tx_fim)
    marcas = ", ".join("?" for _ in _TIPOS_CONTA)
    rows = con.execute(f"""
        SELECT t.id, t.descricao, t.data, t.conferido, t.tipo, ({EFEITO_SQL}) AS efeito
        FROM transacao t
        WHERE t.conta_id = ? AND t.tipo IN ({marcas})
          AND date(t.data) BETWEEN date(?, ?) AND date(?, ?)
        ORDER BY t.data, t.id
    """, (conta_id, *_TIPOS_CONTA, cand_ini, f"-{tolerancia_dias} days",
          cand_fim, f"+{tolerancia_dias} days")).fetchall()
    app = [dict(r) for r in rows]
    usados: set[int] = set()

    def achar(valor: int, data: str, exato: bool) -> dict | None:
        melhor, melhor_dist = None, None
        for a in app:
            if a["id"] in usados or _dias(a["data"], data) > tolerancia_dias:
                continue
            if exato:
                if a["efeito"] != valor:
                    continue
            else:
                if (a["efeito"] > 0) != (valor > 0):   # sinais diferentes: não é o mesmo
                    continue
                margem = max(200, round(abs(valor) * 0.05))   # até 5% ou R$ 2,00
                if abs(a["efeito"] - valor) > margem:
                    continue
            dist = _dias(a["data"], data)
            if melhor is None or dist < melhor_dist:
                melhor, melhor_dist = a, dist
        return melhor

    for ln in linhas:   # 1ª passada: casamento exato
        a = achar(ln["valor_centavos"], ln["data"], exato=True)
        if a:
            usados.add(a["id"])
            ln["_app"] = a
    for ln in linhas:   # 2ª passada: divergências no que sobrou
        if "_app" not in ln:
            a = achar(ln["valor_centavos"], ln["data"], exato=False)
            if a:
                usados.add(a["id"])
                ln["_div"] = a

    casados, divergencias, so_banco_src = [], [], []
    for ln in linhas:
        if "_app" in ln:
            casados.append({"banco": _ofx_pub(ln), "app": _app_pub(ln["_app"])})
        elif "_div" in ln:
            divergencias.append({"banco": _ofx_pub(ln), "app": _app_pub(ln["_div"]),
                                 "diferenca_centavos": ln["valor_centavos"] - ln["_div"]["efeito"]})
        else:
            so_banco_src.append(ln)
    _sugerir_categorias(con, so_banco_src)
    so_banco = [{**_ofx_pub(ln), "categoria_sugerida": ln.get("categoria_sugerida")}
                for ln in so_banco_src]
    # "Só no app" só dentro do período do extrato: um lançamento fora da janela não tem como
    # ser cobrado por este extrato, então não é falso-positivo.
    so_app = [_app_pub(a) for a in app
              if a["id"] not in usados and rep_ini <= a["data"][:10] <= rep_fim]

    return {"conta_id": conta_id, "ini": rep_ini, "fim": rep_fim, "tolerancia_dias": tolerancia_dias,
            "casados": casados, "divergencias": divergencias,
            "so_banco": so_banco, "so_app": so_app,
            "resumo": {"linhas_extrato": len(linhas), "casados": len(casados),
                       "divergencias": len(divergencias), "so_banco": len(so_banco),
                       "so_app": len(so_app)}}


def aplicar(con: sqlite3.Connection, conta_id: int, conferir_ids: list[int],
            criar: list[dict], renomear: list[dict] | None = None) -> dict:
    """Marca como conferidos os lançamentos casados, renomeia os ajustados e cria os que faltavam."""
    renomeados = 0
    for item in (renomear or []):
        novo = (item.get("descricao") or "").strip()
        if novo:
            tx.editar(con, int(item["id"]), {"descricao": novo})
            renomeados += 1
    conferidos = 0
    for id_ in conferir_ids:
        tx.editar(con, id_, {"conferido": 1})
        conferidos += 1
    criados = 0
    for linha in criar:
        valor = int(linha["valor_centavos"])
        quando = linha["data"]
        if not isinstance(quando, date):
            quando = date.fromisoformat(quando)
        nova = tx.NovaTransacao(
            tipo="receita" if valor > 0 else "despesa",
            descricao=(linha.get("descricao") or "").strip() or "Lançamento do extrato",
            valor_centavos=abs(valor),
            data=quando,
            conta_id=conta_id,
            categoria_id=linha.get("categoria_id"),
        )
        ids = tx.criar(con, nova)
        for id_ in ids:
            tx.editar(con, id_, {"conferido": 1})
        criados += 1
    return {"conferidos": conferidos, "criados": criados, "renomeados": renomeados}


def _chave_descricao(texto: str) -> str:
    """Normaliza uma descrição para casar textos parecidos de extrato: sem acentos,
    sem dígitos nem pontuação, espaços colapsados, maiúsculas. Assim 'TED 12345 Aluguel'
    e 'TED 67890 ALUGUEL' viram ambas 'TED ALUGUEL' e caem na mesma categoria aprendida."""
    t = unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode()
    t = re.sub(r"[0-9]+", " ", t)
    t = re.sub(r"[^A-Za-z ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip().upper()


def _sugerir_categorias(con: sqlite3.Connection, linhas: list[dict]) -> None:
    """Preenche 'categoria_sugerida' em cada linha 'só no banco', aprendendo com o histórico:
    a categoria mais usada em lançamentos com a MESMA descrição normalizada e o mesmo tipo
    (receita/despesa). Não grava nada — é só um palpite para a tela já vir preenchida.

    Como cada linha lançada guarda a sua descrição, o acerto melhora sozinho: da próxima vez
    que um 'PIX MERCADO X' aparecer, ele já vem na categoria que você usou antes."""
    if not linhas:
        return
    historico: dict[tuple[str, str], Counter] = {}
    for r in con.execute(
            "SELECT descricao, tipo, categoria_id FROM transacao "
            "WHERE categoria_id IS NOT NULL AND tipo IN ('receita', 'despesa')"):
        chave = _chave_descricao(r["descricao"])
        if chave:
            historico.setdefault((chave, r["tipo"]), Counter())[r["categoria_id"]] += 1
    for ln in linhas:
        tipo = "receita" if ln["valor_centavos"] > 0 else "despesa"
        contagem = historico.get((_chave_descricao(ln["descricao"]), tipo))
        ln["categoria_sugerida"] = contagem.most_common(1)[0][0] if contagem else None


def _ofx_pub(ln: dict) -> dict:
    return {"fitid": ln["fitid"], "data": ln["data"],
            "valor_centavos": ln["valor_centavos"], "descricao": ln["descricao"]}


def _app_pub(a: dict) -> dict:
    return {"id": a["id"], "data": a["data"], "descricao": a["descricao"],
            "valor_centavos": a["efeito"], "tipo": a["tipo"], "conferido": a["conferido"]}
