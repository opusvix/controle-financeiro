"""Leitura da fatura do C6 em XLSX (a planilha vem protegida por senha)."""
from pathlib import Path

import pytest

from app.services import fatura_leitor as F

AMOSTRA = Path(__file__).parent / "dados" / "c6_fatura_amostra.xlsx"
# Cabeçalho de um contêiner OLE2 (é o que o C6 entrega: xlsx criptografado).
OLE2 = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64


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
