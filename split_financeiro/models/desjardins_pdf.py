"""Leitura do extrato mensal da Desjardins (PDF do AccèsD).

A Desjardins só entrega PDF. O leitor pega cada caractere com a sua posição,
remonta as linhas e separa as colunas pela posição do cabeçalho de cada seção
(PCA = conta corrente, TS 1 = investimento, SHR = cota). Entrada ou saída é
decidido pela diferença do saldo linha a linha, que também confere a leitura:
se o valor impresso não bater com a diferença do saldo, a importação para.
"""

import datetime
import re

try:
    from pdfminer.high_level import extract_pages
    from pdfminer.layout import LAParams, LTChar
except ImportError:  # pragma: no cover
    extract_pages = None

MESES = {
    m: i + 1
    for i, m in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split())
}


def _chars(obj):
    if isinstance(obj, LTChar):
        yield obj
    elif hasattr(obj, "__iter__"):
        for o in obj:
            yield from _chars(o)


def _linhas(arquivo):
    """Linhas da página: lista de caracteres (x0, x1, texto), de cima para baixo."""
    for pagina in extract_pages(arquivo, laparams=LAParams()):
        yield None  # começo de página
        # Agrupa por altura: caracteres a menos de 3 pontos na vertical são da mesma
        # linha.
        chars = sorted(
            (c for c in _chars(pagina) if c.get_text().strip()),
            key=lambda c: -(c.y0 + c.y1) / 2,
        )
        linha, ref = [], None
        for c in chars:
            meio = (c.y0 + c.y1) / 2
            if ref is not None and ref - meio > 3:
                yield sorted(linha)
                linha = []
            if not linha:
                ref = meio
            linha.append((c.x0, c.x1, c.get_text()))
        if linha:
            yield sorted(linha)


def _texto(chars):
    out, ult = "", None
    for x0, x1, t in chars:
        if ult is not None and x0 - ult > 1.2:
            out += " "
        out += t
        ult = x1
    return out.strip()


def _numero(chars):
    t = _texto(chars).replace(" ", "").replace("$", "")
    m = re.fullmatch(r"(-?)(\d+\.\d{2})(-?)", t)
    if not m:
        return None
    return -float(m.group(2)) if (m.group(1) or m.group(3)) else float(m.group(2))


def ler(arquivo):  # noqa: C901
    """Devolve (ano, folio, secoes). secoes = {"PCA":
    {"inicio", "saldo", "linhas"}, ...}
    """
    if extract_pages is None:
        raise ValueError(
            "O leitor de PDF (pdfminer) não está instalado no servidor do Odoo."
        )
    ano, folio, secoes, atual, cols = None, None, {}, None, None
    for chars in _linhas(arquivo):
        if chars is None:
            atual, cols = None, None
            continue
        txt = _texto(chars)
        if folio is None:
            m = re.search(r"(\d{5,})\s*Page\s*\d+\s*of\s*\d+", txt)
            if m:
                folio = m.group(1)
        if ano is None:
            m = re.search(r"to\s*[A-Za-z]+\s*\d+,\s*(\d{4})", txt)
            if m:
                ano = int(m.group(1))
        if txt.startswith("Date") and "Balance" in txt:
            # Posição das colunas, lida do cabeçalho de cada seção.
            nomes = {"Code": None, "Withdrawal": None, "Balance": None}
            for n in nomes:
                for i in range(len(chars) - len(n) + 1):
                    if "".join(c[2] for c in chars[i : i + len(n)]) == n:
                        nomes[n] = chars[i][0]
                        break
            cols = nomes
            continue
        primeiro = chars[0][0]
        if primeiro < 48:
            if txt.startswith("PCA"):
                atual = "PCA"
            elif txt.startswith("TS"):
                atual = "TS" + re.match(r"TS\s*(\d*)", txt).group(1)
            elif txt.startswith("SHR"):
                atual = "SHR"
            else:
                continue
            secoes.setdefault(atual, {"inicio": None, "linhas": []})
            continue
        if "SERVICE CHARGE SUMMARY" in txt or "SAVINGS AND INVESTMENT" in txt:
            if "SERVICE" in txt:
                atual = None
            continue
        if not atual or not cols or cols["Code"] is None:
            continue
        s = secoes[atual]
        cx, wx, bx = cols["Code"], cols["Withdrawal"], cols["Balance"]
        data = [c for c in chars if c[0] < cx - 3]
        codigo = [c for c in chars if cx - 3 <= c[0] < cx + 22]
        descr = [c for c in chars if cx + 22 <= c[0] < wx - 5]
        valores = [c for c in chars if wx - 5 <= c[0] < bx - 16]
        saldo_c = [c for c in chars if c[0] >= bx - 16]
        saldo = _numero(saldo_c) if saldo_c else None
        if "Balance forward" in txt:
            s["aguardando"] = saldo is None
            if saldo is not None:
                s["inicio"] = s["saldo"] = saldo
            continue
        if s.get("aguardando") and saldo is not None and not descr:
            s["inicio"] = s["saldo"] = saldo
            s["aguardando"] = False
            continue
        dt = re.match(r"^([A-Z]{3})\s*(\d{1,2})$", _texto(data))
        pendente = s.get("pendente")
        if dt and dt.group(1) in MESES and saldo is None:
            # Descrição longa: os valores vêm na linha de baixo.
            s["pendente"] = (dt, _texto(codigo), _texto(descr))
            continue
        if pendente and not data and saldo is not None:
            dt, cod_txt, desc_txt = pendente
            s["pendente"] = None
            codigo = [(0, 0, cod_txt)]
            descr = [(0, 0, (desc_txt + " " + _texto(descr)).strip())]
        if dt and dt.group(1) in MESES and saldo is not None and valores:
            diff = round(saldo - s["saldo"], 2)
            valor = abs(diff)
            s["linhas"].append(
                {
                    "data": datetime.date(ano, MESES[dt.group(1)], int(dt.group(2))),
                    "codigo": _texto(codigo),
                    "descricao": _texto(descr),
                    "valor": diff,
                    "saldo": saldo,
                }
            )
            conferido = _numero(valores)
            if conferido is not None and abs(conferido - valor) > 0.005:
                raise ValueError(f"{arquivo}: valor não bate com o saldo em: {txt}")
            s["saldo"] = saldo
        elif s["linhas"] and saldo is None and not valores and descr and not data:
            s["linhas"][-1]["descricao"] += " " + _texto(descr)
    return ano, folio, secoes
