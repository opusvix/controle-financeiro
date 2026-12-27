"""Leitura de cupom por IA (cupom_ia): tudo testável sem rede nem chave real.

A chamada à API é trocada por um dublê (monkeypatch) nos testes de ponta a ponta;
a montagem do cupom e o parse do JSON são funções puras.
"""
import io

import pytest
from PIL import Image

from app.services import cupom_ia, cupons


# JSON transcrito como o modelo devolveria (com cercas ``` e texto em volta).
# Dados FICTÍCIOS de propósito (loja, CNPJ, códigos): fixture nunca leva nota real.
_RESPOSTA = """Segue o cupom lido:
```json
{"loja":"SUPERMERCADO EXEMPLO LTDA","cnpj":"11.111.111/0001-11","cidade":"CIDADE EXEMPLO","uf":"ES",
 "numero":"123456","serie":"101","emissao":"2026-01-02T10:00:00",
 "itens":[
  {"descricao":"FILE DE FRANGO","codigo":"1234567890123","quantidade":"1,000","unidade":"UN","valor_unitario":"15,98","valor_total":"15,98","desconto":"1,00"},
  {"descricao":"QUEIJO MINAS","codigo":"3149","quantidade":"0,458","unidade":"KG","valor_unitario":"67,80","valor_total":"31,05","desconto":"0,00"},
  {"descricao":"REFRIGERANTE COLA","codigo":"7650000000000","quantidade":"1,000","unidade":"UN","valor_unitario":"5,89","valor_total":"5,89","desconto":"0,91"}
 ],"valor_pago":null}
```"""


def _imagem_bytes(largura=1200, altura=3000):
    buf = io.BytesIO()
    Image.new("RGB", (largura, altura), "white").save(buf, format="JPEG")
    return buf.getvalue()


def test_json_do_texto_tolera_cercas_e_texto_em_volta():
    dados = cupom_ia._json_do_texto(_RESPOSTA)
    assert dados["loja"] == "SUPERMERCADO EXEMPLO LTDA"
    assert len(dados["itens"]) == 3


def test_json_do_texto_sem_json_falha_com_mensagem():
    with pytest.raises(cupons.CupomInvalido, match="reconhec"):
        cupom_ia._json_do_texto("desculpe, não consegui ler o cupom")


def test_monta_cupom_canonico_com_desconto_por_item():
    cup = cupom_ia.montar_cupom(cupom_ia._json_do_texto(_RESPOSTA))
    assert cup["origem"] == "ia"
    assert cup["emitente"]["nome"] == "SUPERMERCADO EXEMPLO LTDA"
    assert cup["emitente"]["cnpj"] == "11111111000111"      # só dígitos
    assert cup["emitente"]["uf"] == "ES"
    assert cup["numero"] == "123456" and cup["serie"] == "101"
    assert len(cup["itens"]) == 3
    primeiro = cup["itens"][0]
    assert primeiro["codigo"] == "1234567890123"
    assert primeiro["quantidade_milesimos"] == 1000
    assert primeiro["valor_total_centavos"] == 1598
    assert primeiro["desconto_centavos"] == 100
    # bruto = soma dos itens; desconto = soma dos descontos; pagar = bruto - desconto
    assert cup["valor_total_centavos"] == 1598 + 3105 + 589
    assert cup["desconto_centavos"] == 100 + 0 + 91
    assert cup["valor_pagar_centavos"] == cup["valor_total_centavos"] - cup["desconto_centavos"]
    # sem "valor_pago" na nota, a conferência bate (líquido dos itens == valor a pagar)
    assert cupons.conferir(cup)["confere"] is True


def test_item_sem_preco_unitario_deriva_do_total():
    dados = {"itens": [{"descricao": "ARROZ", "quantidade": "1,000",
                        "unidade": "UN", "valor_total": "4,50"}]}
    cup = cupom_ia.montar_cupom(dados)
    assert cup["itens"][0]["preco_unitario_centavos"] == 450


def test_cupom_sem_itens_falha():
    with pytest.raises(cupons.CupomInvalido, match="itens"):
        cupom_ia.montar_cupom({"loja": "X", "itens": []})


def test_ler_ponta_a_ponta_com_api_dublada(monkeypatch):
    chamado = {}

    def fake_chamar(api_key, modelo, faixas):
        chamado["modelo"] = modelo
        chamado["faixas"] = len(faixas)
        return _RESPOSTA

    monkeypatch.setattr(cupom_ia, "_chamar", fake_chamar)
    cup = cupom_ia.ler("cupom.jpg", _imagem_bytes(), api_key="chave-falsa-de-teste", modelo="meu-modelo")
    assert cup["origem"] == "ia" and len(cup["itens"]) == 3
    assert chamado["modelo"] == "meu-modelo"
    assert chamado["faixas"] >= 2          # foto comprida foi fatiada em faixas verticais


def test_ler_sem_chave_recusa():
    with pytest.raises(cupons.CupomInvalido, match="não está ligada"):
        cupom_ia.ler("cupom.jpg", _imagem_bytes(), api_key="")


class _FakeBloco:
    def __init__(self, texto):
        self.type = "text"
        self.text = texto


class _FakeMsg:
    content = [_FakeBloco("parte1 "), _FakeBloco("parte2")]


def _cliente_que_levanta(exc):
    class _Msgs:
        def create(self, **kwargs):
            raise exc
    return lambda api_key: type("C", (), {"messages": _Msgs()})()


def _erro_status(codigo):
    import anthropic
    import httpx
    resp = httpx.Response(codigo, request=httpx.Request("POST", "https://api.anthropic.com"))
    classe = {401: anthropic.AuthenticationError, 404: anthropic.NotFoundError,
              429: anthropic.RateLimitError}[codigo]
    return classe("erro", response=resp, body=None)


def test_chave_recusada_vira_mensagem_clara(monkeypatch):
    monkeypatch.setattr(cupom_ia, "_cliente", _cliente_que_levanta(_erro_status(401)))
    with pytest.raises(cupons.CupomInvalido, match="chave"):
        cupom_ia._chamar("chave-invalida", "m", ["dados"])


def test_modelo_inexistente_vira_mensagem_clara(monkeypatch):
    monkeypatch.setattr(cupom_ia, "_cliente", _cliente_que_levanta(_erro_status(404)))
    with pytest.raises(cupons.CupomInvalido, match="modelo"):
        cupom_ia._chamar("chave-de-teste", "modelo-errado", ["dados"])


def test_sem_internet_vira_mensagem_clara(monkeypatch):
    import anthropic
    import httpx
    erro = anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com"))
    monkeypatch.setattr(cupom_ia, "_cliente", _cliente_que_levanta(erro))
    with pytest.raises(cupons.CupomInvalido, match="internet"):
        cupom_ia._chamar("chave-de-teste", "m", ["dados"])


def test_erro_400_mostra_o_motivo_real_da_api(monkeypatch):
    """Num 400, a mensagem traz o MOTIVO que a API devolveu (não só o código)."""
    import anthropic
    import httpx
    resp = httpx.Response(400, request=httpx.Request("POST", "https://api.anthropic.com"))
    erro = anthropic.BadRequestError(
        "erro", response=resp,
        body={"error": {"message": "images: as dimensões excedem o máximo permitido"}})
    monkeypatch.setattr(cupom_ia, "_cliente", _cliente_que_levanta(erro))
    with pytest.raises(cupons.CupomInvalido, match="dimensões excedem o máximo"):
        cupom_ia._chamar("chave", "claude-sonnet-5-6", ["x"])


def test_resposta_da_api_e_concatenada(monkeypatch):
    monkeypatch.setattr(cupom_ia, "_cliente", lambda api_key: type("C", (), {
        "messages": type("M", (), {"create": lambda self, **k: _FakeMsg()})()})())
    assert cupom_ia._chamar("chave", "m", ["x"]) == "parte1 parte2"
