"""Leitura da fatura do C6 em XLSX (a planilha vem protegida por senha)."""
import io
import re
import zipfile
from pathlib import Path

import openpyxl
import pytest

from app.services import fatura_leitor as F

AMOSTRA = Path(__file__).parent / "dados" / "c6_fatura_amostra.xlsx"
# Cabeçalho de um contêiner OLE2 (é o que o C6 entrega: xlsx criptografado).
OLE2 = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64


def _xlsx_com_dimensao_a1(linhas) -> bytes:
    """Monta um xlsx e força <dimension ref="A1"/> — como o C6 gera de verdade.

    Nesse modo o openpyxl read_only confia na dimensão e lê só a 1ª linha; é o
    que escondia o cabeçalho da fatura. O leitor tem de varrer tudo mesmo assim.
    """
    buf = io.BytesIO()
    wb = openpyxl.Workbook()
    ws = wb.active
    for linha in linhas:
        ws.append(linha)
    wb.save(buf)
    buf.seek(0)
    entrada = zipfile.ZipFile(buf, "r")
    saida = io.BytesIO()
    zout = zipfile.ZipFile(saida, "w", zipfile.ZIP_DEFLATED)
    for nome in entrada.namelist():
        dados = entrada.read(nome)
        if nome == "xl/worksheets/sheet1.xml":
            dados = re.sub(rb'<dimension ref="[^"]*"\s*/>', b'<dimension ref="A1"/>', dados)
        zout.writestr(nome, dados)
    zout.close()
    return saida.getvalue()


def test_le_fatura_c6_xlsx_sem_senha():
    d = F.ler("fatura.xlsx", AMOSTRA.read_bytes())
    assert d["banco"] == "C6"
    # 6 compras (inclui o estorno negativo, que NÃO é pagamento) + 1 pagamento da fatura.
    assert len(d["linhas"]) == 6 and len(d["pagamentos"]) == 1
    assert d["pagamentos"][0]["descricao"] == "Pagamento Fatura PIX PDF"
    assert d["pagamentos"][0]["valor_centavos"] == -50000
    assert d["total_compras"] == 52345 and d["total_pagamentos"] == -50000
    pneus = d["linhas"][0]
    assert (pneus["data"], pneus["final"], pneus["parcela"], pneus["total_parcelas"],
            pneus["valor_centavos"]) == ("2026-06-05", "1118", 6, 6, 30000)
    # "Única" vira parcela vazia; o estorno negativo continua como item (não é pagamento).
    assert d["linhas"][1]["parcela"] is None
    estorno = next(l for l in d["linhas"] if l["descricao"] == "ESTORNO AJUSTE")
    assert estorno["valor_centavos"] == -1230


def test_reconhece_cabecalho_baguncado():
    # O arquivo cru do C6 difere do reexportado: espaço duplo, NBSP, CAIXA, acento.
    # O leitor deve achar as colunas mesmo assim (e não confundir Valor R$ com US$).
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Nome: FULANO   Cartao C6 Platinum"])
    ws.append([" DATA  DE\u00a0COMPRA ", "NOME NO CARTAO", "Final do  Cartao", "Categoria",
               "DESCRICAO", "Parcela", "Valor (em US$)", "Cotacao (em R$)", "VALOR  (EM  R$)"])
    ws.append(["05/06/2026", "FULANO", "1118", "Auto", "PNEUS", "6/6", 0, 0, 367.66])
    ws.append(["10/06/2026", "FULANO", "1118", "Mercado", "PAGAMENTO FATURA", "Unica", 0, 0, -500.00])
    buf = io.BytesIO()
    wb.save(buf)

    d = F.ler("fatura.xlsx", buf.getvalue())
    assert len(d["linhas"]) == 1 and len(d["pagamentos"]) == 1
    assert d["total_compras"] == 36766          # pegou o Valor (em R$), não o US$ (que era 0)
    assert d["linhas"][0]["parcela"] == 6 and d["linhas"][0]["total_parcelas"] == 6
    assert d["pagamentos"][0]["valor_centavos"] == -50000


def test_dimensao_a1_do_c6_le_todas_as_linhas():
    # Regressão do bug real: o C6 declara <dimension ref="A1"/>, o que no modo
    # read_only fazia o openpyxl ler só a 1ª linha (o cabeçalho sumia). Sem o
    # reset_dimensions() isto lê 1 linha e quebra em "não reconheci as colunas".
    blob = _xlsx_com_dimensao_a1([
        ["Nome: FULANO   Cartao C6 Platinum"],
        ["Data de compra", "Nome no cartao", "Final do Cartao", "Categoria",
         "Descricao", "Parcela", "Valor (em US$)", "Cotacao (em R$)", "Valor (em R$)"],
        ["05/06/2026", "F", "1118", "Auto", "PNEUS", "6/6", 0, 0, 367.66],
        ["31/10/2026", "F", "1118", "Saude", "FARMA", "2/2", 0, 0, 135.36],
        ["10/06/2026", "F", "1118", "-", "Pagamento Fatura PIX PDF", "Unica", 0, 0, -500.00],
    ])
    d = F.ler("fatura.xlsx", blob)
    assert len(d["linhas"]) == 2 and len(d["pagamentos"]) == 1
    assert d["total_compras"] == 50302 and d["total_pagamentos"] == -50000


def test_xlsx_protegido_sem_senha_pede_senha():
    with pytest.raises(F.FaturaProtegida, match="senha"):
        F.ler("fatura.xlsx", OLE2)


def test_xlsx_protegido_senha_errada():
    # OLE2 inválido + senha: o decifrador falha -> FaturaProtegida (não derruba com outro erro).
    with pytest.raises(F.FaturaProtegida):
        F.ler("fatura.xlsx", OLE2, senha="00000000000")


def test_arquivo_que_nao_e_xlsx_nao_vira_pedido_de_senha():
    with pytest.raises(F.FaturaInvalida) as e:
        F.ler("fatura.xlsx", b"isto nao e um xlsx")
    assert not isinstance(e.value, F.FaturaProtegida)


def test_faturaprotegida_e_subclasse_de_faturainvalida():
    # O router trata FaturaInvalida -> 422; FaturaProtegida precisa continuar sendo pega por isso.
    assert issubclass(F.FaturaProtegida, F.FaturaInvalida)
