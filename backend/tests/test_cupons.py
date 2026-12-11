import json
from pathlib import Path

import pytest

from app.services import cupons
from app.services.transacoes import RegraViolada

AMOSTRA = Path(__file__).parent / "dados" / "sefaz_es_padaria.html"


def test_le_pagina_salva_da_sefaz_es():
    c = cupons.ler_sefaz_html(AMOSTRA.read_bytes())
    assert c["emitente"] == {"nome": "PADARIA IDEAL LTDA", "cnpj": "05932696000108",
                             "cidade": "Vila Velha", "uf": "ES"}
    assert c["numero"] == "379430" and c["serie"] == "13"
    assert c["emissao"] == "2026-10-21T16:45:12"
    assert c["chave"] == "32261005932696000108650130003794301133794308"
    assert [i["descricao"] for i in c["itens"]] == [
        "MORT DF SEARA KG", "PAO DE HOT DOG KG", "PAO DE HOT DOG KG", "PAO FRANCES KG"]
    mort = c["itens"][0]
    assert (mort["codigo"], mort["quantidade_milesimos"], mort["unidade"],
            mort["preco_unitario_centavos"], mort["valor_total_centavos"]) == ("5595", 106, "KG", 3890, 412)
    assert c["valor_pagar_centavos"] == 2917
    assert cupons.conferir(c)["confere"]


def test_pagina_sem_itens_explica_o_que_fazer():
    with pytest.raises(cupons.CupomInvalido, match="captcha"):
        cupons.ler_sefaz_html("<html><div class='cf-turnstile'></div>captcha</html>")


def test_desconto_no_total_e_rateado():
    c = cupons.normalizar_json({"itens": [
        {"descricao": "A", "valor_total_centavos": 1000},
        {"descricao": "B", "valor_total_centavos": 333}], "desconto_centavos": 100})
    assert [i["desconto_centavos"] for i in c["itens"]] == [76, 24]
    assert c["valor_pagar_centavos"] == 1233 and cupons.conferir(c)["confere"]


def _ids(con):
    conta = con.execute("SELECT id FROM conta WHERE nome = 'Carteira'").fetchone()[0]
    cat = lambda n: con.execute("SELECT id FROM categoria WHERE nome = ?", (n,)).fetchone()[0]  # noqa: E731
    return conta, cat("Padaria"), cat("Carnes")


def test_lanca_com_itens_aprende_e_bloqueia_duplicado(con):
    conta, padaria, carnes = _ids(con)
    c = cupons.ler_sefaz_html(AMOSTRA.read_bytes())
    r = cupons.lancar(con, c, conta_id=conta, categorias={1: carnes, 2: padaria})
    assert r["valor_centavos"] == 2917 and r["itens"] == 4
    t = con.execute("SELECT * FROM transacao WHERE id = ?", (r["transacao_id"],)).fetchone()
    assert (t["tipo"], t["data"], t["categoria_id"], t["descricao"]) == (
        "despesa", "2026-10-21", None, "PADARIA IDEAL LTDA")
    # O 3º item (mesmo pão do 2º) herda Padaria; o 4º herda a mais frequente (Padaria).
    cats = [r[0] for r in con.execute("SELECT categoria_id FROM item ORDER BY seq")]
    assert cats == [carnes, padaria, padaria, padaria]
    # Painel divide a compra por categoria de item.
    from app.services.painel import despesas_por_categoria
    fatias = {f["categoria"]: f["total"] for f in despesas_por_categoria(con, "2026-10")}
    assert fatias == {"Alimentação": 2917}

    de_novo = cupons.preparar(con, cupons.ler_sefaz_html(AMOSTRA.read_bytes()))
    assert de_novo["ja_lancado"] is not None
    assert [i["categoria_sugerida"] for i in de_novo["cupom"]["itens"]] == [carnes, padaria, padaria, padaria]
    with pytest.raises(RegraViolada, match="já foi lançado"):
        cupons.lancar(con, de_novo["cupom"], conta_id=conta)


def test_sugere_nome_usual_pelo_codigo_da_loja(con):
    conta, padaria, carnes = _ids(con)
    # Lança o cupom da padaria: grava os itens com código (ex.: MORT DF SEARA KG, cód. 5595).
    cupons.lancar(con, cupons.ler_sefaz_html(AMOSTRA.read_bytes()),
                  conta_id=conta, categorias={1: carnes, 2: padaria})
    # Nova compra na MESMA loja, MESMO código 5595, mas com a descrição escrita diferente.
    cupom = {"emitente": {"cnpj": "05932696000108"},
             "itens": [{"seq": 1, "descricao": "MORTADELA SEARA", "codigo": "5595"},
                       {"seq": 2, "descricao": "MORT DF SEARA KG", "codigo": "5595"},
                       {"seq": 3, "descricao": "ITEM NOVO SEM HISTORICO", "codigo": "9999"}]}
    cupons.sugerir_categorias(con, cupom)
    itens = cupom["itens"]
    # Código conhecido com descrição diferente → sugere o nome usual.
    assert itens[0]["nome_sugerido"] == "MORT DF SEARA KG"
    # Mesmo código, mas a descrição já é a usual → nada a sugerir.
    assert itens[1]["nome_sugerido"] is None
    # Código sem histórico → nada a sugerir.
    assert itens[2]["nome_sugerido"] is None
    # E a categoria continua sendo aprendida pelo código (como já era).
    assert itens[0]["categoria_sugerida"] == carnes


def test_codigo_com_zeros_a_esquerda_casa_na_sugestao(con):
    """Código lido pela foto ("05595") casa com o da SEFAZ ("5595") na sugestão."""
    conta, padaria, carnes = _ids(con)
    cupons.lancar(con, cupons.ler_sefaz_html(AMOSTRA.read_bytes()),
                  conta_id=conta, categorias={1: carnes, 2: padaria})
    # Mesma loja, MESMO produto, mas o código veio completado com zero (como a foto faz).
    cupom = {"emitente": {"cnpj": "05932696000108"},
             "itens": [{"seq": 1, "descricao": "MORTADELA OUTRO NOME", "codigo": "05595"}]}
    cupons.sugerir_categorias(con, cupom)
    assert cupom["itens"][0]["categoria_sugerida"] == carnes           # categoria casou
    assert cupom["itens"][0]["nome_sugerido"] == "MORT DF SEARA KG"    # nome usual casou


def test_pago_em_pontos_reduz_a_despesa_sem_mexer_no_preco(con):
    """Pontos de fidelidade (Stix) = redutor da despesa, como cashback: a transação
    fica com o valor que realmente saiu da conta; o preço do item não muda."""
    conta, padaria, carnes = _ids(con)
    c = cupons.ler_sefaz_html(AMOSTRA.read_bytes())
    bruto = c["valor_pagar_centavos"]          # 2917 (líquido dos itens)
    r = cupons.lancar(con, c, conta_id=conta, categorias={1: carnes, 2: padaria},
                      pago_pontos_centavos=300)
    assert r["valor_centavos"] == bruto - 300          # o que saiu da conta
    assert r["valor_documento_centavos"] == bruto      # valor do cupom
    assert r["pago_pontos_centavos"] == 300
    t = con.execute("SELECT valor_centavos FROM transacao WHERE id = ?", (r["transacao_id"],)).fetchone()
    assert t["valor_centavos"] == bruto - 300
    # O documento guarda o valor cheio e registra os pontos no leitura_json.
    d = con.execute("SELECT valor_total_centavos, leitura_json FROM documento WHERE id = ?",
                    (r["documento_id"],)).fetchone()
    assert d["valor_total_centavos"] == bruto
    assert json.loads(d["leitura_json"])["pago_pontos_centavos"] == 300
    # O preço líquido do item (para a tela Preços) continua pelo valor real, sem desconto de pontos.
    p = con.execute("SELECT preco_liquido_unitario_centavos FROM v_preco ORDER BY item_id LIMIT 1").fetchone()
    assert p["preco_liquido_unitario_centavos"] == round(412 * 1000 / 106)


def test_pontos_nao_podem_cobrir_o_cupom_inteiro(con):
    conta, padaria, carnes = _ids(con)
    c = cupons.ler_sefaz_html(AMOSTRA.read_bytes())
    with pytest.raises(RegraViolada, match="pontos"):
        cupons.lancar(con, c, conta_id=conta, categorias={1: carnes, 2: padaria},
                      pago_pontos_centavos=c["valor_pagar_centavos"])


def test_api_ler_e_lancar(cliente):
    r = cliente.post("/api/cupons/ler", files={"arquivo": ("ideal.html", AMOSTRA.read_bytes(), "text/html")})
    assert r.status_code == 200 and r.json()["conferencia"]["confere"]
    contas = cliente.get("/api/contas").json()
    cats = cliente.get("/api/categorias").json()
    padaria = next(x["id"] for x in cats if x["nome"] == "Padaria")
    r2 = cliente.post("/api/cupons/lancar", json={"cupom": r.json()["cupom"], "conta_id": contas[0]["id"],
                                                   "categorias": {"1": padaria}, "arquivo": "ideal.html"})
    assert r2.status_code == 201, r2.text
    assert cliente.post("/api/cupons/lancar", json={"cupom": r.json()["cupom"],
                                                    "conta_id": contas[0]["id"]}).status_code == 422
    ruim = cliente.post("/api/cupons/ler", files={"arquivo": ("x.html", b"<html>nada</html>", "text/html")})
    assert ruim.status_code == 422


def test_perim_30_itens_com_desconto_no_total():
    c = cupons.ler_sefaz_html((AMOSTRA.parent / "sefaz_es_perim.html").read_bytes())
    assert c["emitente"]["cnpj"] == "06955576000512" and len(c["itens"]) == 30
    assert (c["valor_total_centavos"], c["desconto_centavos"], c["valor_pagar_centavos"]) == (38871, 1365, 37506)
    queijo = c["itens"][3]
    assert (queijo["quantidade_milesimos"], queijo["preco_unitario_centavos"], queijo["valor_total_centavos"]) == (458, 8950, 4099)
    assert sum(i["desconto_centavos"] for i in c["itens"]) == 1365
    assert cupons.conferir(c)["confere"]


def test_apagar_libera_cupom_e_sugere_pagamento(cliente):
    ler = lambda: cliente.post("/api/cupons/ler", files={"arquivo": ("i.html", AMOSTRA.read_bytes(), "text/html")}).json()  # noqa: E731
    r = ler()
    assert r["pagamento_sugerido"] is None
    conta = cliente.get("/api/contas").json()[0]["id"]
    padaria = next(x["id"] for x in cliente.get("/api/categorias").json() if x["nome"] == "Padaria")
    t = cliente.post("/api/cupons/lancar", json={"cupom": r["cupom"], "conta_id": conta,
                                                  "categorias": {"1": padaria}}).json()["transacao_id"]
    r2 = ler()
    assert r2["ja_lancado"] and r2["pagamento_sugerido"] == {"conta_id": conta, "cartao_id": None}
    assert cliente.delete(f"/api/transacoes/{t}").status_code == 204
    r3 = ler()
    assert r3["ja_lancado"] is None
    assert cliente.post("/api/cupons/lancar", json={"cupom": r3["cupom"], "conta_id": conta,
                                                     "categorias": {"1": padaria}}).status_code == 201


def test_lancamento_de_cupom_nao_muda_valor_mas_troca_pagamento(cliente):
    r = cliente.post("/api/cupons/ler", files={"arquivo": ("i.html", AMOSTRA.read_bytes(), "text/html")}).json()
    conta = cliente.get("/api/contas").json()[0]["id"]
    cartao = cliente.post("/api/cartoes", json={"nome": "BB JU", "bandeira": "Visa", "final": "3756",
        "limite_centavos": 0, "dia_fechamento": 3, "dia_vencimento": 10}).json()["id"]
    padaria = next(x["id"] for x in cliente.get("/api/categorias").json() if x["nome"] == "Padaria")
    t = cliente.post("/api/cupons/lancar", json={"cupom": r["cupom"], "conta_id": conta,
                                                  "categorias": {"1": padaria}}).json()["transacao_id"]
    assert cliente.patch(f"/api/transacoes/{t}", json={"valor_centavos": 1}).status_code == 422
    assert cliente.patch(f"/api/transacoes/{t}", json={"cartao_id": cartao}).json()["tipo"] == "despesa_cartao"


def test_cupom_antigo_so_precos_nao_cria_despesa_mas_entra_no_historico(con):
    """A despesa já veio do Mobills: o cupom entra só para o controle de preços."""
    conta, padaria, carnes = _ids(con)
    antes = con.execute("SELECT COUNT(*) FROM transacao").fetchone()[0]
    c = cupons.ler_sefaz_html(AMOSTRA.read_bytes())
    r = cupons.lancar(con, c, categorias={1: carnes, 2: padaria}, so_precos=True)
    assert r["transacao_id"] is None and r["so_precos"] and r["itens"] == 4
    assert con.execute("SELECT COUNT(*) FROM transacao").fetchone()[0] == antes
    # Preço por kg da mortadela (4,12 por 0,106 kg), datado e com a loja do cupom.
    p = con.execute("SELECT data, estabelecimento_id, preco_liquido_unitario_centavos FROM v_preco "
                    "ORDER BY item_id LIMIT 1").fetchone()
    assert p["data"] == "2026-10-21" and p["estabelecimento_id"] is not None
    assert p["preco_liquido_unitario_centavos"] == round(412 * 1000 / 106)
    # Não pode registrar de novo, e as categorias aprendidas valem para o próximo cupom da loja.
    de_novo = cupons.preparar(con, cupons.ler_sefaz_html(AMOSTRA.read_bytes()))
    assert de_novo["ja_lancado"]["so_precos"] == 1
    assert [i["categoria_sugerida"] for i in de_novo["cupom"]["itens"]][:2] == [carnes, padaria]
    with pytest.raises(RegraViolada, match="já foi lançado"):
        cupons.lancar(con, de_novo["cupom"], conta_id=conta)


def test_api_so_precos_dispensa_pagamento(cliente):
    c = cliente.post("/api/cupons/ler", files={"arquivo": ("ideal.html", AMOSTRA.read_bytes(), "text/html")}).json()
    cats = {i["seq"]: 1 for i in c["cupom"]["itens"]}
    r = cliente.post("/api/cupons/lancar", json={"cupom": c["cupom"], "categorias": cats, "so_precos": True})
    assert r.status_code == 201 and r.json()["transacao_id"] is None


def test_avisa_quando_a_despesa_ja_esta_no_app(con):
    conta, _, _ = _ids(con)
    con.execute("INSERT INTO transacao (tipo, descricao, valor_centavos, data, conta_id, origem, origem_id) "
                "VALUES ('despesa', 'PADARIA IDEAL', 2917, '2026-10-22', ?, 'mobills', 'x1')", (conta,))
    r = cupons.preparar(con, cupons.ler_sefaz_html(AMOSTRA.read_bytes()))
    assert r["despesa_parecida"]["descricao"] == "PADARIA IDEAL"
    assert r["despesa_parecida"]["data"] == "2026-10-22"
