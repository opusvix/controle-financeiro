"""Ler o cupom fiscal por IA (modelo de visão da Anthropic), para os cupons que o
OCR local não dá conta — tipicamente o cupom de supermercado, longo, com dezenas de
itens em letra miúda e linhas de "Desconto Item".

Só é usado quando o João liga a chave no `.env` (ANTHROPIC_API_KEY). Sem a chave, o
app segue no OCR local, grátis e offline (ver `cupom_ocr.py`).

Estratégia: a foto vai para o modelo, que TRANSCREVE cada item (nome, código de
barras, quantidade, preço, desconto) e devolve um JSON. Aqui a gente só converte esse
JSON para o mesmo "cupom lido" que a tela de revisão já conhece (igual ao `.json` de
pedido em `cupons.normalizar_json`) — então a revisão/edição e o lançamento não mudam.
Nada é gravado: o João confere e corrige na tela antes de salvar, como sempre.

Usamos a biblioteca OFICIAL da Anthropic (`anthropic`), importada só quando a chave
existe. Quando a API recusa a chamada, mostramos o MOTIVO que ela devolve (não só o
código), para não ficar no escuro.
"""
from __future__ import annotations

import base64
import io
import json
import re

from .cupons import CupomInvalido, _centavos, _limpo, _milesimos

# Modelo de visão padrão; o João pode trocar no .env com CF_MODELO_IA se a conta dele
# usar outro nome de modelo. Mantido configurável de propósito: nome de modelo muda.
MODELO_PADRAO = "claude-sonnet-5-6"
_LARGURA_MAX = 1240          # reduz a foto (cupom é estreito) p/ legível e econômico
_ALTURA_TILE = 1600          # fatia vertical: mantém a letra legível em cupom comprido
_SOBRE = 120                 # sobreposição entre fatias, p/ não cortar uma linha no meio

_PROMPT = (
    "Você recebe a foto de um CUPOM FISCAL brasileiro (NFC-e/cupom de supermercado), "
    "às vezes dividida em faixas verticais (leia de cima para baixo, na ordem). "
    "TRANSCREVA fielmente, sem inventar nem completar o que não estiver legível. "
    "Responda APENAS com um JSON (sem texto fora dele, sem ```), neste formato:\n"
    '{"loja": "...", "cnpj": "...", "cidade": "...", "uf": "..", '
    '"numero": "...", "serie": "...", "emissao": "AAAA-MM-DDTHH:MM:SS", '
    '"itens": [{"descricao": "nome do produto como está no cupom", '
    '"codigo": "código de barras ou código do item (só dígitos)", '
    '"quantidade": "1,000", "unidade": "UN", "valor_unitario": "0,00", '
    '"valor_total": "0,00", "desconto": "0,00"}], "valor_pago": "0,00"}\n'
    "Regras: um objeto por item, NA ORDEM do cupom; não pule itens repetidos. "
    "quantidade com 3 casas (ex.: 1,000 ou 0,458); unidade UN ou KG. "
    "valor_total é o valor do item ANTES do desconto; desconto é o 'Desconto Item' "
    "daquela linha (0,00 se não houver). Use vírgula decimal. "
    "Campo que não aparecer na foto: use null. Não escreva mais nada além do JSON."
)


def disponivel(api_key: str | None) -> bool:
    return bool(api_key)


# --------------------------------------------------------------------- imagem
def _imagem_pil(nome: str, conteudo: bytes):
    """Devolve a foto como PIL.Image RGB (abre .jpg/.png/... ou extrai a maior do PDF)."""
    from PIL import Image

    if nome.lower().endswith(".pdf"):
        from pypdf import PdfReader
        try:
            leitor = PdfReader(io.BytesIO(conteudo))
            fotos = [img for pag in leitor.pages for img in getattr(pag, "images", [])]
        except Exception as e:                       # noqa: BLE001 - pypdf lança vários tipos
            raise CupomInvalido(f"Não consegui abrir o PDF: {e}") from e
        if not fotos:
            raise CupomInvalido("Este PDF não tem imagem de cupom. Se for página da SEFAZ, "
                                "salve-a como .html; se for a foto do cupom, mande .jpg/.png.")
        maior = max(fotos, key=lambda f: getattr(f.image, "width", 0) * getattr(f.image, "height", 0))
        return maior.image.convert("RGB")
    try:
        return Image.open(io.BytesIO(conteudo)).convert("RGB")
    except Exception as e:                           # noqa: BLE001 - Pillow lança vários tipos
        raise CupomInvalido("Não consegui abrir a imagem. Use um arquivo .jpg, .png ou .pdf.") from e


def _faixas_base64(img) -> list[str]:
    """Reduz a largura e fatia a foto comprida em faixas verticais (JPEG base64)."""
    if img.width > _LARGURA_MAX:
        nova_alt = round(img.height * _LARGURA_MAX / img.width)
        img = img.resize((_LARGURA_MAX, nova_alt))
    faixas = []
    y = 0
    while y < img.height:
        corte = img.crop((0, y, img.width, min(y + _ALTURA_TILE, img.height)))
        buf = io.BytesIO()
        corte.save(buf, format="JPEG", quality=80)
        faixas.append(base64.b64encode(buf.getvalue()).decode("ascii"))
        if y + _ALTURA_TILE >= img.height:
            break
        y += _ALTURA_TILE - _SOBRE
    return faixas


# ----------------------------------------------------------------------- API
def _cliente(api_key: str):
    """Cria o cliente oficial da Anthropic (import tardio: só pesa quando a IA é usada)."""
    try:
        import anthropic
    except ImportError as e:
        raise CupomInvalido("A leitura por IA precisa do pacote 'anthropic'. Gere o aplicativo "
                            "de novo (ou instale 'anthropic') e tente outra vez.") from e
    return anthropic.Anthropic(api_key=api_key)


def _motivo_api(e) -> str:
    """O motivo REAL que a API devolveu (não só o código), para não ficar no escuro."""
    corpo = getattr(e, "body", None)
    if isinstance(corpo, dict):
        err = corpo.get("error")
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"]).strip()[:300]
    msg = getattr(e, "message", None)
    return (str(msg).strip()[:300] if msg else "")


def _chamar(api_key: str, modelo: str, faixas: list[str]) -> str:
    import anthropic

    blocos = [{"type": "image",
               "source": {"type": "base64", "media_type": "image/jpeg", "data": b}}
              for b in faixas]
    blocos.append({"type": "text", "text": _PROMPT})
    try:
        msg = _cliente(api_key).messages.create(
            model=modelo, max_tokens=8000,
            messages=[{"role": "user", "content": blocos}])
    except anthropic.APIStatusError as e:
        cod = getattr(e, "status_code", None)
        if cod in (401, 403):
            raise CupomInvalido("A chave da leitura por IA foi recusada. "
                                "Confira a chave no arquivo .env e tente de novo.") from e
        if cod == 404:
            raise CupomInvalido(f"O modelo de IA '{modelo}' não foi encontrado na sua conta. "
                                "Ajuste CF_MODELO_IA no .env.") from e
        if cod == 429:
            raise CupomInvalido("A leitura por IA atingiu o limite de uso agora há pouco. "
                                "Espere um instante e tente de novo.") from e
        motivo = _motivo_api(e)
        extra = f" Motivo: {motivo}" if motivo else ""
        raise CupomInvalido(f"A leitura por IA falhou (erro {cod}).{extra}") from e
    except anthropic.APIConnectionError as e:
        raise CupomInvalido("Não consegui falar com a leitura por IA (sem internet?). "
                            "Verifique a conexão e tente de novo.") from e
    partes = [b.text for b in msg.content if getattr(b, "type", None) == "text"]
    return "".join(partes).strip()


def _json_do_texto(texto: str) -> dict:
    t = re.sub(r"^```(?:json)?|```$", "", texto.strip(), flags=re.MULTILINE).strip()
    ini, fim = t.find("{"), t.rfind("}")
    if ini == -1 or fim == -1:
        raise CupomInvalido("A leitura por IA não devolveu um cupom reconhecível. Tente de novo.")
    try:
        return json.loads(t[ini:fim + 1])
    except json.JSONDecodeError as e:
        raise CupomInvalido(f"A leitura por IA devolveu um formato inesperado: {e}") from e


# -------------------------------------------------------------- montar cupom
def montar_cupom(dados: dict) -> dict:
    """Converte o JSON transcrito pela IA no 'cupom lido' que a revisão conhece."""
    brutos = dados.get("itens") or []
    if not brutos:
        raise CupomInvalido("A leitura por IA não encontrou itens no cupom. "
                            "Tente uma foto mais nítida, com o cupom inteiro no quadro.")
    itens: list[dict] = []
    for seq, it in enumerate(brutos, start=1):
        if not isinstance(it, dict):
            continue
        total = _centavos(str(it.get("valor_total") or "0"))
        qtd = _milesimos(str(it.get("quantidade") or "1")) or 1000
        unit = it.get("valor_unitario")
        desc = _centavos(str(it.get("desconto") or "0"))
        codigo = re.sub(r"\D", "", str(it.get("codigo") or "")) or None
        itens.append({
            "seq": seq,
            "descricao": _limpo(str(it.get("descricao") or "")) or "(sem nome — confira)",
            "codigo": codigo,
            "quantidade_milesimos": qtd,
            "unidade": (str(it.get("unidade") or "UN").upper().strip() or "UN")[:3],
            "preco_unitario_centavos": _centavos(str(unit)) if unit else (total * 1000 // qtd),
            "valor_total_centavos": total,
            "desconto_centavos": desc,
        })
    if not itens:
        raise CupomInvalido("A leitura por IA não encontrou itens válidos no cupom.")
    bruto = sum(i["valor_total_centavos"] for i in itens)
    desconto = sum(i["desconto_centavos"] for i in itens)
    pago = dados.get("valor_pago")
    uf = (str(dados.get("uf")).upper()[:2] if dados.get("uf") else None)
    return {
        "origem": "ia",
        "tipo_documento": "nfce",
        "chave": None,
        "emitente": {"nome": _limpo(str(dados.get("loja") or "")),
                     "cnpj": re.sub(r"\D", "", str(dados.get("cnpj") or "")) or None,
                     "cidade": (_limpo(str(dados.get("cidade"))) if dados.get("cidade") else None),
                     "uf": uf},
        "numero": (str(dados.get("numero")) if dados.get("numero") else None),
        "serie": (str(dados.get("serie")) if dados.get("serie") else None),
        "emissao": (str(dados.get("emissao")) if dados.get("emissao") else None),
        "itens": itens,
        "valor_total_centavos": bruto,
        "desconto_centavos": desconto,
        "valor_pagar_centavos": _centavos(str(pago)) if pago else bruto - desconto,
    }


def ler(nome: str, conteudo: bytes, api_key: str, modelo: str | None = None) -> dict:
    if not api_key:
        raise CupomInvalido("A leitura por IA não está ligada (falta a chave no .env).")
    faixas = _faixas_base64(_imagem_pil(nome, conteudo))
    texto = _chamar(api_key, modelo or MODELO_PADRAO, faixas)
    return montar_cupom(_json_do_texto(texto))
