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


def test_desconto_no_total_nao_suja_o_preco_do_item():
    # Desconto que vem SÓ no total da nota (sem linha por item) não é rateado nos itens:
    # o preço de cada produto continua o real (p/ a aba Preços) e o desconto entra como
    # abatimento da nota. O fechamento (itens − desconto = a pagar) continua batendo.
    c = cupons.normalizar_json({"itens": [
        {"descricao": "A", "valor_total_centavos": 1000},
        {"descricao": "B", "valor_total_centavos": 333}], "desconto_centavos": 100})
    assert [i["desconto_centavos"] for i in c["itens"]] == [0, 0]   # preço real intacto
    assert c["desconto_centavos"] == 100                            # desconto fica na nota
    assert c["valor_pagar_centavos"] == 1233
    conf = cupons.conferir(c)
    assert conf["desconto_nota"] == 100 and conf["confere"]


def test_desconto_por_item_fica_no_item():
    # Quando a nota traz desconto POR item, ele continua no próprio item (não é "nota").
    c = cupons.normalizar_json({"itens": [
        {"descricao": "A", "valor_total_centavos": 1000, "desconto_centavos": 80},
        {"descricao": "B", "valor_total_centavos": 333, "desconto_centavos": 20}]})
    assert [i["desconto_centavos"] for i in c["itens"]] == [80, 20]
    assert cupons.desconto_nota_centavos(c) == 0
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


def test_sugestao_usa_a_categoria_mais_frequente_do_codigo(con):
    """Um lançamento errado isolado não deve virar sugestão: vale a MAIORIA, não o último.

    Caso real: espaguete (cód. 138190) na mesma loja estava 2x em Alimentação e 1x
    (o mais recente) em Internet e telefone por engano. A sugestão deve ser Alimentação.
    """
    cat = lambda n: con.execute("SELECT id FROM categoria WHERE nome = ?", (n,)).fetchone()[0]  # noqa: E731
    aliment, internet = cat("Alimentação"), cat("Internet e telefone")
    loja = con.execute("INSERT INTO estabelecimento (cnpj, nome) VALUES ('99999999000199', 'LOJA')").lastrowid

    def grava_item(categoria_id):
        doc = con.execute("INSERT INTO documento (tipo, arquivo, estabelecimento_id) "
                          "VALUES ('nfce', 'x', ?)", (loja,)).lastrowid
        con.execute("""INSERT INTO item (documento_id, seq, codigo, descricao_lida, categoria_id,
                       quantidade_milesimos, preco_unitario_centavos, valor_total_centavos)
                       VALUES (?, 1, '138190', 'ESPAGUETE', ?, 1000, 598, 598)""", (doc, categoria_id))

    grava_item(aliment)                 # 1ª compra: certa
    grava_item(aliment)                 # 2ª compra: certa
    grava_item(internet)                # 3ª (a mais recente): errada, isolada

    cupom = {"emitente": {"cnpj": "99999999000199"},
             "itens": [{"seq": 1, "descricao": "ESPAGUETE NOVO", "codigo": "138190"}]}
    cupons.sugerir_categorias(con, cupom)
    assert cupom["itens"][0]["categoria_sugerida"] == aliment   # maioria vence o mais recente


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
    # O desconto do total NÃO suja os itens: cada preço fica o real; o desconto fica na nota.
    assert all(i["desconto_centavos"] == 0 for i in c["itens"])
    assert cupons.desconto_nota_centavos(c) == 1365
    conf = cupons.conferir(c)
    assert conf["desconto_nota"] == 1365 and conf["confere"]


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


# --------------------------------------------------------------------------- SEFAZ PDF
PDF_DFE = Path(__file__).parent / "dados" / "sefaz_es_padaria_dfe.pdf"

# Cupom sintético (texto como o pypdf extrai do PDF da SEFAZ) com pagamento COMBINADO:
# parte no débito, parte em crédito da loja (código 05 = redutor, não sai da conta).
SEFAZ_PDF_TEXTO = """\
Dados da NF-e: 11111111111111111111111111111111111111111111
Modelo
65
Série
2
Número
777
Data de Emissão
18/12/2026 10:00:00-03:00
Emitente
CNPJ
11.111.111/0001-11
Dados do Emitente
Nome / Razão Social
LOJA TESTE LTDA
Município
3205200 - Vila Velha
UF
ES
Dados do Destinatário
Dados dos Produtos e Serviços
Num. Descrição Qtd. Unidade
Comercial
Valor(R$)
1 PRODUTO A UN 1,0000 UN 60,00
Código do Produto
111
Valor unitário de comercialização
60,0000000000
2 PRODUTO B UN 2,0000 UN 40,00
Código do Produto
222
Valor unitário de comercialização
20,0000000000
Valor Total dos Produtos
100,00
Valor Total dos Descontos
0,00
Valor Total da NFe
100,00
Formas de Pagamento
Meio de Pagamento Descrição do Meio de Pagamento Valor do Pagamento
4 - Cartão de Débito 90,00
5 - Crédito Loja 10,00
Troco
"""


def test_le_nfce_no_pdf_da_sefaz():
    """O PDF novo 'Impressão DFe' é texto: lê itens, totais e — a novidade — o pagamento."""
    c = cupons.ler_arquivo("nota.pdf", PDF_DFE.read_bytes())
    assert c["origem"] == "sefaz" and c["tipo_documento"] == "nfce"
    assert c["emitente"] == {"nome": "PADARIA IDEAL LTDA", "cnpj": "05932696000108",
                             "cidade": "Vila Velha", "uf": "ES"}
    assert c["numero"] == "401509" and c["serie"] == "13"
    assert c["emissao"] == "2026-12-18T09:18:51"
    assert c["chave"] == "32261205932696000108650130004015091134015094"
    assert [i["descricao"] for i in c["itens"]] == [
        "PAO DE HOT DOG KG", "PAO DE HOT DOG KG", "SALGADO ASSADO UN", "SALGADO FRITO UN"]
    pao = c["itens"][0]
    assert (pao["codigo"], pao["quantidade_milesimos"], pao["unidade"],
            pao["preco_unitario_centavos"], pao["valor_total_centavos"]) == ("6309", 338, "KG", 3890, 1315)
    assert c["valor_total_centavos"] == 5053 and c["valor_pagar_centavos"] == 5053
    assert cupons.conferir(c)["confere"]
    # A forma de pagamento veio na própria nota (a página HTML nunca trazia).
    assert c["pagamentos"] == [{"codigo": "04", "descricao": "Cartão de Débito",
                                "grupo": "conta", "valor_centavos": 5053}]


def test_pagamento_combinado_separa_credito_loja_como_redutor():
    c = cupons.ler_sefaz_pdf(SEFAZ_PDF_TEXTO)
    assert c["chave"] == "11111111111111111111111111111111111111111111"
    assert c["numero"] == "777" and c["serie"] == "2"
    assert [i["codigo"] for i in c["itens"]] == ["111", "222"]
    assert c["valor_pagar_centavos"] == 10000
    assert c["pagamentos"] == [
        {"codigo": "04", "descricao": "Cartão de Débito", "grupo": "conta", "valor_centavos": 9000},
        {"codigo": "05", "descricao": "Crédito Loja", "grupo": "pontos", "valor_centavos": 1000}]
    det = cupons.pagamento_detectado(c)
    assert det["pago_pontos_centavos"] == 1000      # crédito da loja = redutor
    assert det["tipo"] == "conta" and det["descricao"] == "Cartão de Débito"
    assert det["valor_reais_centavos"] == 9000


def test_pagamento_credito_sugere_cartao():
    texto = SEFAZ_PDF_TEXTO.replace("4 - Cartão de Débito 90,00\n5 - Crédito Loja 10,00",
                                    "3 - Cartão de Crédito 100,00")
    c = cupons.ler_sefaz_pdf(texto)
    det = cupons.pagamento_detectado(c)
    assert det["tipo"] == "cartao" and det["pago_pontos_centavos"] == 0


def test_preparar_do_pdf_expoe_pagamento_detectado(con):
    c = cupons.ler_arquivo("nota.pdf", PDF_DFE.read_bytes())
    r = cupons.preparar(con, c)
    assert r["pagamento_detectado"]["descricao"] == "Cartão de Débito"
    assert r["pagamento_detectado"]["pago_pontos_centavos"] == 0
    # Cupom sem pagamento (HTML antigo) não tem o campo preenchido.
    assert cupons.preparar(con, cupons.ler_sefaz_html(AMOSTRA.read_bytes()))["pagamento_detectado"] is None


def test_pdf_de_foto_sem_texto_nao_e_sefaz():
    """PDF escaneado (sem texto) não bate os marcadores → cai no OCR, não no leitor SEFAZ."""
    assert cupons.parece_sefaz_dfe("") is False
    assert cupons.parece_sefaz_dfe("qualquer coisa") is False
    assert cupons.parece_sefaz_dfe(SEFAZ_PDF_TEXTO) is True
    with pytest.raises(cupons.CupomInvalido, match="SEFAZ"):
        cupons.ler_sefaz_pdf("texto que não é uma nota")


def test_lanca_cupom_do_pdf_com_credito_da_loja(con):
    """Fluxo real: PDF traz débito + crédito loja; lança só o que saiu da conta."""
    conta = con.execute("SELECT id FROM conta WHERE nome = 'Carteira'").fetchone()[0]
    cat = con.execute("SELECT id FROM categoria LIMIT 1").fetchone()[0]
    c = cupons.ler_sefaz_pdf(SEFAZ_PDF_TEXTO)
    det = cupons.pagamento_detectado(c)
    r = cupons.lancar(con, c, conta_id=conta, categorias={1: cat, 2: cat},
                      pago_pontos_centavos=det["pago_pontos_centavos"])
    assert r["valor_documento_centavos"] == 10000      # nota cheia
    assert r["valor_centavos"] == 9000                 # o que saiu da conta (= parte no débito)
    assert r["pago_pontos_centavos"] == 1000


def test_fechamento_perim_desconto_e_credito_loja(con):
    """Cadeia completa (caso Perim 11/12): itens brutos − desconto da nota − crédito loja.

    itens 484,25 − desconto da nota 26,11 = a pagar 458,14 − crédito loja 6,49 = 451,65.
    O preço real de cada item fica intacto (ex.: espaguete 5,98 continua 5,98).
    """
    conta = con.execute("SELECT id FROM conta WHERE nome = 'Carteira'").fetchone()[0]
    cat = con.execute("SELECT id FROM categoria LIMIT 1").fetchone()[0]
    c = cupons.normalizar_json({
        "itens": [{"descricao": f"ITEM {n}", "valor_total_centavos": v}
                  for n, v in enumerate([47827, 598], start=1)] +   # resto + espaguete 5,98
                 [{"descricao": "ITEM 3", "valor_total_centavos": 0}],
        "desconto_centavos": 2611})
    # Ajuste os totais p/ fechar em 484,25 (resto = 484,25 − 5,98).
    assert c["valor_total_centavos"] == 48425 and c["desconto_centavos"] == 2611
    assert c["valor_pagar_centavos"] == 45814            # 484,25 − 26,11
    assert c["itens"][1]["valor_total_centavos"] == 598  # espaguete: preço real intacto
    r = cupons.lancar(con, c, conta_id=conta,
                      categorias={1: cat, 2: cat, 3: cat}, pago_pontos_centavos=649)
    assert r["valor_itens_centavos"] == 48425            # itens brutos
    assert r["desconto_nota_centavos"] == 2611           # abatimento da nota
    assert r["valor_documento_centavos"] == 45814        # total a pagar
    assert r["valor_centavos"] == 45165                  # o que saiu do cartão/conta
    assert r["pago_pontos_centavos"] == 649
    # O item do espaguete entra no banco pelo preço real (bom p/ a aba Preços).
    esp = con.execute("SELECT valor_total_centavos, desconto_centavos FROM item "
                      "WHERE documento_id = ? AND seq = 2", (r["documento_id"],)).fetchone()
    assert (esp["valor_total_centavos"], esp["desconto_centavos"]) == (598, 0)
