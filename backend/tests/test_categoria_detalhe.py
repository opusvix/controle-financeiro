"""Drill-down 'ver os itens' (painel.detalhe_categoria) e edição de categorias.

O total do drill-down tem de BATER com o número do Dashboard/Relatórios, inclusive
quando a compra tem itens de cupom em categorias diferentes.
"""
from datetime import date

from app.services import painel, transacoes
from app.services.transacoes import NovaTransacao


def _conta(con):
    return con.execute("SELECT id FROM conta WHERE nome = 'Carteira'").fetchone()[0]


def _cat(con, nome):
    return con.execute("SELECT id FROM categoria WHERE nome = ?", (nome,)).fetchone()[0]


def _item(con, transacao_id, categoria_id, descricao, bruto, desconto=0):
    con.execute(
        "INSERT INTO item (transacao_id, seq, descricao_lida, categoria_id, quantidade_milesimos, "
        "unidade, preco_unitario_centavos, desconto_centavos, valor_total_centavos) "
        "VALUES (?, 1, ?, ?, 1000, 'un', ?, ?, ?)",
        (transacao_id, descricao, categoria_id, bruto, desconto, bruto))


def test_total_bate_com_dashboard_e_quebra_por_subcategoria(con):
    conta = _conta(con)
    merc, horti = _cat(con, "Mercado"), _cat(con, "Hortifruti")
    transacoes.criar(con, NovaTransacao(tipo="despesa", descricao="Compra", valor_centavos=30000,
                                        data=date(2026, 9, 10), conta_id=conta, categoria_id=merc))
    transacoes.criar(con, NovaTransacao(tipo="despesa", descricao="Feira", valor_centavos=12000,
                                        data=date(2026, 9, 15), conta_id=conta, categoria_id=horti))

    aliment = _cat(con, "Alimentação")
    do_dash = {c["categoria_id"]: c for c in painel.despesas_por_categoria(con, "2026-09")}
    det = painel.detalhe_categoria(con, aliment, "despesa", "2026-09-01", "2026-09-30")

    assert det["total"] == 42000 == do_dash[aliment]["total"]
    subs = {g["categoria"]: g for g in det["subcategorias"]}
    assert subs["Mercado"]["total"] == 30000 and subs["Hortifruti"]["total"] == 12000
    assert {i["descricao"] for g in det["subcategorias"] for i in g["itens"]} == {"Compra", "Feira"}


def test_itens_de_cupom_entram_na_categoria_do_item(con):
    conta = _conta(con)
    merc, horti = _cat(con, "Mercado"), _cat(con, "Hortifruti")
    # Uma compra com dois itens de cupom em subcategorias diferentes da mesma mãe.
    t = transacoes.criar(con, NovaTransacao(tipo="despesa", descricao="Supermercado",
                                            valor_centavos=10000, data=date(2026, 9, 20),
                                            conta_id=conta, categoria_id=merc))[0]
    _item(con, t, merc, "Arroz", 6000)
    _item(con, t, horti, "Banana", 4000)

    aliment = _cat(con, "Alimentação")
    det = painel.detalhe_categoria(con, aliment, "despesa", "2026-09-01", "2026-09-30")
    do_dash = {c["categoria_id"]: c for c in painel.despesas_por_categoria(con, "2026-09")}
    assert det["total"] == 10000 == do_dash[aliment]["total"]
    subs = {g["categoria"]: g["total"] for g in det["subcategorias"]}
    assert subs == {"Mercado": 6000, "Hortifruti": 4000}

    # Clicar só na subcategoria Hortifruti traz só a banana.
    so_horti = painel.detalhe_categoria(con, horti, "despesa", "2026-09-01", "2026-09-30")
    assert so_horti["total"] == 4000
    assert [i["descricao"] for g in so_horti["subcategorias"] for i in g["itens"]] == ["Banana"]


def test_credito_cartao_abate_no_detalhe(con):
    conta = _conta(con)
    merc = _cat(con, "Mercado")
    cartao = con.execute(
        "INSERT INTO cartao (nome, bandeira, final, limite_centavos, dia_fechamento, dia_vencimento) "
        "VALUES ('C', 'v', '1234', 100000, 1, 10)").lastrowid
    transacoes.criar(con, NovaTransacao(tipo="despesa_cartao", descricao="Compra", valor_centavos=20000,
                                        data=date(2026, 11, 4), cartao_id=cartao, categoria_id=merc))
    transacoes.criar(con, NovaTransacao(tipo="credito_cartao", descricao="Estorno", valor_centavos=5000,
                                        data=date(2026, 11, 6), cartao_id=cartao, categoria_id=merc))
    aliment = _cat(con, "Alimentação")
    det = painel.detalhe_categoria(con, aliment, "despesa", "2026-11-01", "2026-11-30")
    assert det["total"] == 15000  # 200,00 - 50,00


def test_receita_detalhe(con):
    conta = _conta(con)
    sal = _cat(con, "Salário")
    transacoes.criar(con, NovaTransacao(tipo="receita", descricao="Salário", valor_centavos=500000,
                                        data=date(2026, 9, 5), conta_id=conta, categoria_id=sal))
    det = painel.detalhe_categoria(con, sal, "receita", "2026-09-01", "2026-09-30")
    assert det["total"] == 500000
    assert det["subcategorias"][0]["itens"][0]["descricao"] == "Salário"
