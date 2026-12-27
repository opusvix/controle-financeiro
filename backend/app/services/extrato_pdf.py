"""Leitor de extrato de conta em PDF (hoje: Itaú).

A conciliação de conta nasceu só com OFX. Alguns bancos — o Itaú, no caso do
João — só entregam o extrato em PDF. Este leitor transforma esse PDF de TEXTO
nas MESMAS linhas que o OFX produz ({fitid, data, valor_centavos, descricao}),
para a conciliação tratar os dois do mesmo jeito.

Como o extrato do Itaú se apresenta (conferido num extrato real):
- vem do lançamento MAIS RECENTE para o mais antigo;
- cada dia pode começar com uma linha de SALDO — só data + valor, sem descrição —
  que NÃO é lançamento e é ignorada;
- o VALOR carrega o sinal: negativo = saída; sem sinal = entrada;
- uma descrição longa quebra em várias linhas, e o valor fica no FIM da última
  (às vezes sozinho numa linha);
- "Posição consolidada", "Limites" e "Aviso" marcam o fim dos lançamentos.
"""
from __future__ import annotations

import io
import re

from pypdf import PdfReader


class ExtratoInvalido(Exception):
    """O PDF não foi reconhecido como um extrato de conta legível."""


# Linha que começa com data dd/mm/aaaa.
_DATA = re.compile(r"^(\d{2})/(\d{2})/(\d{4})\b")
# Valor monetário no FIM da linha, com a descrição (opcional) antes dele.
_FIM_VALOR = re.compile(r"^(.*?)\s*(-?\d{1,3}(?:\.\d{3})*,\d{2})$")
# A linha inteira é só um valor (caso da descrição que terminou na linha anterior).
_SO_VALOR = re.compile(r"^-?\d{1,3}(?:\.\d{3})*,\d{2}$")
# A partir destas seções não há mais lançamentos.
_PARAR = ("Posição consolidada", "Limites", "Aviso")
# "Período de visualização: 01/12/2026 até 27/12/2026" — delimita o extrato.
_PERIODO = re.compile(
    r"Per[íi]odo[^:]*:\s*(\d{2})/(\d{2})/(\d{4})\s*at[ée]\s*(\d{2})/(\d{2})/(\d{4})", re.I)


def _centavos(valor: str) -> int:
    """'1.450,33' -> 145033 ; '-25,88' -> -2588 (centavos, com sinal)."""
    return round(float(valor.replace(".", "").replace(",", ".")) * 100)


def _iso(dd: str, mm: str, aaaa: str) -> str:
    return f"{aaaa}-{mm}-{dd}"


def ler_texto(texto: str) -> list[dict]:
    """Interpreta o TEXTO já extraído de um extrato do Itaú e devolve os lançamentos.

    Cada lançamento vira {fitid, data (ISO), valor_centavos (com sinal), descricao} —
    o mesmo formato do leitor de OFX, para a conciliação não precisar saber a origem.
    """
    linhas: list[dict] = []
    pend: dict | None = None          # lançamento multi-linha aguardando o valor
    contador: dict[tuple, int] = {}   # p/ dar um fitid único a lançamentos idênticos no mesmo dia

    def registrar(data: str, partes: list[str], valor: int) -> None:
        descricao = " ".join(p for p in (s.strip() for s in partes) if p).strip()
        descricao = descricao or "(sem descrição)"
        chave = (data, valor, descricao)
        n = contador.get(chave, 0)
        contador[chave] = n + 1
        # fitid estável: o mesmo lançamento, lido de novo de um PDF de período sobreposto,
        # recebe o mesmo id e é deduplicado lá na frente (igual ao FITID do OFX).
        linhas.append({"fitid": f"pdf|{data}|{valor}|{descricao}|{n}", "data": data,
                       "valor_centavos": valor, "descricao": descricao})

    for bruto in texto.splitlines():
        ln = bruto.strip()
        if not ln:
            continue
        if any(ln.startswith(p) for p in _PARAR):
            break
        m = _DATA.match(ln)
        if m:
            data = _iso(*m.groups())
            resto = ln[m.end():].strip()
            if not resto or _SO_VALOR.match(resto):   # linha de saldo diário -> ignora
                pend = None
                continue
            fim = _FIM_VALOR.match(resto)
            if fim and fim.group(1).strip():          # lançamento completo numa linha só
                registrar(data, [fim.group(1)], _centavos(fim.group(2)))
                pend = None
            else:                                     # início de lançamento multi-linha
                pend = {"data": data, "partes": [resto]}
            continue
        # linha sem data: ou é continuação da descrição, ou é o valor que fecha o lançamento
        if pend is None:
            continue
        fim = _FIM_VALOR.match(ln)
        if fim:
            registrar(pend["data"], pend["partes"] + [fim.group(1)], _centavos(fim.group(2)))
            pend = None
        else:
            pend["partes"].append(ln)
    return linhas


def periodo_texto(texto: str) -> tuple[str, str] | None:
    """Período declarado no extrato ('Período de visualização: … até …'), em ISO. None se ausente."""
    m = _PERIODO.search(texto)
    if not m:
        return None
    d1, m1, a1, d2, m2, a2 = m.groups()
    return (_iso(d1, m1, a1), _iso(d2, m2, a2))


def ler_com_periodo(conteudo: bytes) -> tuple[list[dict], tuple[str, str] | None]:
    """Lê os lançamentos e o período de um extrato de conta em PDF (Itaú). Levanta ExtratoInvalido."""
    try:
        leitor = PdfReader(io.BytesIO(conteudo))
        texto = "\n".join(p.extract_text() or "" for p in leitor.pages)
    except Exception as e:  # PDF corrompido / protegido / não é PDF
        raise ExtratoInvalido("Não consegui abrir o PDF do extrato.") from e
    if "Lançamentos" not in texto and "Extrato" not in texto:
        raise ExtratoInvalido(
            "Não reconheci este PDF como um extrato de conta do Itaú. "
            "Baixe o extrato da conta em PDF pelo app ou internet banking do Itaú e tente de novo.")
    linhas = ler_texto(texto)
    if not linhas:
        raise ExtratoInvalido(
            "Li o PDF, mas não encontrei lançamentos com data e valor. "
            "Confira se é o extrato da conta corrente (e não um comprovante ou uma fatura).")
    return linhas, periodo_texto(texto)


def ler(conteudo: bytes) -> list[dict]:
    """Só os lançamentos de um extrato de conta em PDF (Itaú). Levanta ExtratoInvalido."""
    return ler_com_periodo(conteudo)[0]
