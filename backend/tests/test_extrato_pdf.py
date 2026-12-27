"""Testes do leitor de extrato de conta em PDF (Itaú).

O texto abaixo IMITA o layout do extrato do Itaú, mas é totalmente FICTÍCIO
(nenhum nome, loja, CPF, conta ou valor real) — fixture de teste nunca leva
dado real para o repositório.
"""
import pytest

from app.services import conciliacao, extrato_pdf

# Cobre os casos do layout real:
# - linha de SALDO diário (data + valor, sem descrição) -> ignorar;
# - lançamento completo numa linha só (COMPRA DÉBITO ... -valor);
# - lançamento multi-linha com o valor SOZINHO na última linha (PIX QR / CODE / nome / -valor);
# - lançamento multi-linha com o valor COLADO na última palavra (nome -valor);
# - entrada SEM sinal (crédito) e descrição que contém número;
# - cabeçalho repetido no topo da página 2;
# - "Posição consolidada" em diante não é lançamento.
TEXTO = """FULANO DE TAL
CPF: 000.000.000-00 agência: 0000 conta: 00000-0
Saldo em conta
R$ 1.000,00
Limite da Conta utilizado
R$ 0,00
Extrato conta corrente
Período de visualização: 01/02/2026 até 10/02/2026 Emitido em: 10/02/2026 10:00:00
Lançamentos
Data Lançamentos Descrição Valor (R$) Saldo (R$)
10/02/2026 1.000,00
10/02/2026 PAGAMENTO DE PIX QR
CODE
LOJA EXEMPLO LTDA
-50,00
10/02/2026 COMPRA DÉBITO MERCADO FICTICIO -30,00
09/02/2026 1.080,00
09/02/2026 PIX RECEBIDO BELTRANO DE
SOUZA
200,00
09/02/2026 PAGAMENTO DE PIX QR
CODE
PROVEDOR FICTICIO -99,99
09/02/2026 RENDIMENTOS REND PAGO APLIC AUT
MAIS
0,02
08/02/2026 880,00
08/02/2026 ENTRADA PGTO SALARIO 12345 880,00
Data Lançamentos Descrição Valor (R$) Saldo (R$)
Posição consolidada
Descrição Valor
saldo total disponível R$ 1.000,00
Limites
"""


def test_le_todos_os_lancamentos_e_ignora_saldo_e_rodape():
    linhas = extrato_pdf.ler_texto(TEXTO)
    # 6 lançamentos; as 3 linhas de saldo diário e tudo após "Posição consolidada" ficam de fora.
    assert len(linhas) == 6
    valores = [l["valor_centavos"] for l in linhas]
    assert valores == [-5000, -3000, 20000, -9999, 2, 88000]


def test_datas_viram_iso():
    linhas = extrato_pdf.ler_texto(TEXTO)
    assert linhas[0]["data"] == "2026-02-10"
    assert linhas[-1]["data"] == "2026-02-08"


def test_sinal_distingue_entrada_de_saida():
    linhas = extrato_pdf.ler_texto(TEXTO)
    saidas = [l for l in linhas if l["valor_centavos"] < 0]
    entradas = [l for l in linhas if l["valor_centavos"] > 0]
    assert len(saidas) == 3 and len(entradas) == 3
    # entrada sem sinal, com número no meio da descrição, lida certo
    salario = next(l for l in entradas if "SALARIO" in l["descricao"])
    assert salario["valor_centavos"] == 88000


def test_descricao_multilinha_junta_as_partes():
    linhas = extrato_pdf.ler_texto(TEXTO)
    pix = next(l for l in linhas if l["valor_centavos"] == -5000)
    assert pix["descricao"] == "PAGAMENTO DE PIX QR CODE LOJA EXEMPLO LTDA"
    # valor colado na última palavra também fecha o lançamento
    prov = next(l for l in linhas if l["valor_centavos"] == -9999)
    assert prov["descricao"] == "PAGAMENTO DE PIX QR CODE PROVEDOR FICTICIO"


def test_fitids_sao_unicos():
    linhas = extrato_pdf.ler_texto(TEXTO)
    fitids = [l["fitid"] for l in linhas]
    assert len(set(fitids)) == len(fitids)


def test_lancamentos_identicos_no_mesmo_dia_recebem_fitids_diferentes():
    texto = ("Lançamentos\n"
             "05/02/2026 COMPRA DÉBITO CAFETERIA FICTICIA -12,00\n"
             "05/02/2026 COMPRA DÉBITO CAFETERIA FICTICIA -12,00\n")
    linhas = extrato_pdf.ler_texto(texto)
    assert len(linhas) == 2
    assert linhas[0]["fitid"] != linhas[1]["fitid"]


def test_pdf_sem_jeito_de_extrato_levanta_erro_claro():
    # PDF válido porém sem cara de extrato -> mensagem orientando o João
    with pytest.raises(extrato_pdf.ExtratoInvalido):
        extrato_pdf.ler(b"%PDF-1.4 conteudo qualquer sem lancamentos")


def test_texto_sem_lancamentos_nao_inventa_linhas():
    assert extrato_pdf.ler_texto("Extrato conta corrente\nPosição consolidada\n") == []


def test_le_o_periodo_de_visualizacao():
    assert extrato_pdf.periodo_texto(TEXTO) == ("2026-02-01", "2026-02-10")
    assert extrato_pdf.periodo_texto("extrato sem periodo declarado") is None


# --- Dispatcher da conciliação: escolhe o leitor pela extensão e deduplica por fitid ---

_OFX = (b"<OFX><BANKTRANSLIST>"
        b"<STMTTRN><DTPOSTED>20260210</DTPOSTED><TRNAMT>-50.00</TRNAMT>"
        b"<FITID>A1</FITID><MEMO>COMPRA TESTE</MEMO></STMTTRN>"
        b"</BANKTRANSLIST></OFX>")


def test_dispatcher_roteia_pdf_para_o_leitor_de_pdf(monkeypatch):
    chamado = {}

    def fake(conteudo):
        chamado["pdf"] = True
        return ([{"fitid": "pdf|1", "data": "2026-02-10", "valor_centavos": -100, "descricao": "X"}],
                ("2026-02-01", "2026-02-28"))

    monkeypatch.setattr(extrato_pdf, "ler_com_periodo", fake)
    linhas, periodo = conciliacao.ler_extratos([("extrato.pdf", b"qualquer")])
    assert chamado.get("pdf") and len(linhas) == 1
    assert periodo == ("2026-02-01", "2026-02-28")   # período vem do PDF


def test_dispatcher_le_ofx_e_remove_duplicatas_entre_arquivos():
    # o MESMO ofx subido duas vezes (períodos sobrepostos) não duplica
    linhas, _ = conciliacao.ler_extratos([("jan.ofx", _OFX), ("jan-copia.ofx", _OFX)])
    assert len(linhas) == 1
    assert linhas[0]["valor_centavos"] == -5000


def test_dispatcher_sem_nada_levanta_ofxinvalido():
    with pytest.raises(conciliacao.OFXInvalido):
        conciliacao.ler_extratos([("vazio.ofx", b"<OFX></OFX>")])
