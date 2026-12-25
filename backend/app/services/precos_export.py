"""Exporta a comparação de Preços para uma planilha Excel (.xlsx).

Recebe o mesmo dicionário que `precos.painel` devolve (preços em centavos) e monta:
  • "Produtos"     — uma linha por produto (visão planilha), com preço atual, variação,
                      mais barato e estatísticas;
  • "Preço por loja" — uma linha por (produto, loja), para comparar onde está mais barato;
  • "Histórico"    — uma linha por compra (produto, data, loja, preço), para ver a variação no tempo.

Os preços vão como NÚMERO em reais (não texto), com formato de moeda, para dar para
somar, ordenar e filtrar na própria planilha.
"""
from __future__ import annotations

import io

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

MOEDA = '#,##0.00'             # em Excel pt-BR aparece como 1.234,56
PCT = '0.0"%"'

_NEGRITO = Font(bold=True)
_CAB_FILL = PatternFill("solid", fgColor="E8EAF0")


def _reais(centavos: int | None) -> float | None:
    return None if centavos is None else round(centavos / 100, 2)


def _cabecalho(ws: Worksheet, titulos: list[str]) -> None:
    ws.append(titulos)
    for c in ws[ws.max_row]:
        c.font = _NEGRITO
        c.fill = _CAB_FILL
    ws.freeze_panes = f"A{ws.max_row + 1}"          # mantém o cabeçalho ao rolar


def _largura(ws: Worksheet, larguras: list[int]) -> None:
    for i, w in enumerate(larguras, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w


def _moeda_nas_colunas(ws: Worksheet, linha: int, colunas: list[int]) -> None:
    for col in colunas:
        ws.cell(linha, col).number_format = MOEDA


def _produtos_em_ordem(d: dict) -> list[dict]:
    """Todos os produtos, já na ordem dos grupos (categoria A→Z, produto A→Z)."""
    return [p for g in d["grupos"] for p in g["produtos"]]


def montar_xlsx(d: dict) -> bytes:
    wb = Workbook()

    # --- Produtos (uma linha por produto) -------------------------------------
    ws = wb.active
    ws.title = "Produtos"
    ws.append(["Preços — comparação de produtos"])
    ws["A1"].font = Font(bold=True, size=14)
    r = d["resumo"]
    ws.append([f'{r["produtos"]} produtos · {r["compras"]} compras · {r["lojas"]} lojas · '
               f'{r["subindo"]} subindo · {r["caindo"]} caindo'])
    ws.append([])
    _cabecalho(ws, [
        "Categoria", "Categoria (mãe)", "Produto", "Unidade",
        "Preço atual", "Data", "Loja atual", "Variação",
        "Preço anterior", "Média", "Menor", "Menor em", "Maior",
        "Compras", "Lojas", "Mais barato", "Preço mais barato",
    ])
    for p in _produtos_em_ordem(d):
        barato = p["por_loja"][0] if p["por_loja"] else None
        ws.append([
            p["categoria"] or "(sem categoria)", p["categoria_mae"] or "", p["nome"], p["unidade"],
            _reais(p["preco_atual_centavos"]), p["data_atual"], p["loja_atual"],
            p["variacao_pct"],
            _reais(p["preco_anterior_centavos"]), _reais(p["media_centavos"]),
            _reais(p["menor_centavos"]), p["menor_data"], _reais(p["maior_centavos"]),
            p["compras"], p["lojas"],
            p["melhor_loja"] or "", _reais(barato["preco_centavos"]) if barato else None,
        ])
        linha = ws.max_row
        _moeda_nas_colunas(ws, linha, [5, 9, 10, 11, 13, 17])
        ws.cell(linha, 8).number_format = PCT
    _largura(ws, [20, 18, 30, 8, 12, 12, 20, 10, 13, 11, 11, 12, 11, 9, 7, 20, 15])

    # --- Preço por loja (comparar lojas) --------------------------------------
    ws2 = wb.create_sheet("Preço por loja")
    _cabecalho(ws2, ["Produto", "Unidade", "Loja", "Preço (última compra)", "Data", "Mais barato?"])
    for p in _produtos_em_ordem(d):
        melhor = p["melhor_loja"]
        for s in p["por_loja"]:
            ws2.append([p["nome"], p["unidade"], s["loja"], _reais(s["preco_centavos"]),
                        s["data"], "✓" if s["loja"] == melhor else ""])
            ws2.cell(ws2.max_row, 4).number_format = MOEDA
    _largura(ws2, [30, 8, 22, 20, 12, 12])

    # --- Histórico (variação no tempo) ----------------------------------------
    ws3 = wb.create_sheet("Histórico")
    _cabecalho(ws3, ["Produto", "Unidade", "Data", "Loja", "Preço"])
    for p in _produtos_em_ordem(d):
        for s in p["serie"]:
            ws3.append([p["nome"], p["unidade"], s["data"], s["loja"], _reais(s["preco_centavos"])])
            ws3.cell(ws3.max_row, 5).number_format = MOEDA
    _largura(ws3, [30, 8, 12, 22, 12])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
