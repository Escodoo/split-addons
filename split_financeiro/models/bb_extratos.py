"""Leitura dos extratos do Banco do Brasil que só existem em PDF/xlsx.

- BB Rende Fácil (PDF): linha a linha — Aplicação, Resgate, Rendimento, IR, IOF.
- CDB / RDB e BB Reaplic (PDF): por resgate — Resgate (líquido), IR e
  Rendimento (juros até o mês anterior + juros no mês), como no Bling. O
  "Rendimento mensal" do extrato não entra: é correção do saldo aplicado,
  ainda não resgatado. O saldo fica igual ao capital do extrato.
- Investimentos Fundos - Mensal (PDF): Aplicação, Resgate, IR e IOF por linha
  e o rendimento do mês numa linha só ("Rendimento Bruto" do resumo).
- Fatura do cartão (xlsx do BB): uma linha por compra, IOF, estorno e
  pagamento; o número do cartão de cada seção vai na descrição.

Cada leitor devolve: tipo, conta (ou cartão), saldo inicial e final do
diário, e as linhas com data, valor (já no sinal do diário), tipo da linha e
descrição. A soma das linhas sempre é conferida contra os saldos; se não
bater, a leitura para (melhor parar do que importar errado).
"""

import datetime
import io
import re

from .desjardins_pdf import _linhas, _texto

try:
    from openpyxl import load_workbook
except ImportError:  # pragma: no cover
    load_workbook = None

RE_VALOR = r"-?[\d.]+,\d{2}-?"


def valor_br(texto):
    """'1.234,56' / '57,12-' / '-7.012,35' / 'R$ 0,93' -> float."""
    t = str(texto or "").replace("R$", "").replace(" ", "").strip()
    negativo = t.startswith("-") or t.endswith("-")
    t = t.strip("-").replace(".", "").replace(",", ".")
    if not t:
        return 0.0
    v = float(t)
    return -v if negativo else v


def _data_br(texto):
    return datetime.datetime.strptime(texto, "%d/%m/%Y").date()


class ErroLeitura(ValueError):
    pass


def _conferir(dados):
    soma = round(dados["inicio"] + sum(lin["valor"] for lin in dados["linhas"]), 2)
    if abs(soma - round(dados["fim"], 2)) > 0.011:
        raise ErroLeitura(
            f"a soma das linhas ({soma:,.2f}) não bate com o saldo final do extrato "
            f"({dados['fim']:,.2f}). Nada foi importado."
        )
    return dados


def _linhas_texto(arquivo):
    return [_texto(c) for c in _linhas(arquivo) if c is not None]


def _linhas_com_chars(arquivo):
    return [c for c in _linhas(arquivo) if c is not None]


# ---------------------------------------------------------------- PDF
def ler_pdf(arquivo):
    """Descobre o tipo do PDF do BB e lê."""
    chars = _linhas_com_chars(arquivo)
    textos = [_texto(c) for c in chars]
    corpo = "\n".join(textos)
    if "BB RENDE F" in corpo.upper():
        return _ler_rende_facil(textos)
    if "CDB / RDB" in corpo:
        return _ler_cdb(textos)
    if "Investimentos Fundos" in corpo:
        return _ler_fundos(chars, textos)
    raise ErroLeitura("não reconheci o extrato (Rende Fácil, CDB/RDB ou Fundos do BB).")


def _ler_rende_facil(textos):
    dados = {
        "tipo": "rende_facil",
        "conta": "",
        "inicio": None,
        "fim": None,
        "linhas": [],
    }
    for i, t in enumerate(textos):
        if t.startswith("Agência Conta") and i + 1 < len(textos):
            partes = textos[i + 1].split()
            dados["conta"] = partes[-1] if partes else ""
    padrao = re.compile(
        r"^(\d{2}/\d{2}/\d{4}) (Saldo Anterior|Saldo Final|Resgate|Aplicação|Aplicacao)"
        r"((?: R\$ " + RE_VALOR + r"){5})$"
    )
    for t in textos:
        m = padrao.match(t)
        if not m:
            continue
        data = _data_br(m.group(1))
        historico = m.group(2)
        capital, rend, ir, iof, liquido = (
            valor_br(v) for v in re.findall(RE_VALOR, m.group(3))
        )
        if historico == "Saldo Anterior":
            dados["inicio"] = capital
        elif historico == "Saldo Final":
            dados["fim"] = capital
        elif historico.startswith("Aplica"):
            dados["linhas"].append(
                {
                    "data": data,
                    "tipo": "aplicacao",
                    "valor": liquido,
                    "descricao": "Aplicação Rende Fácil",
                }
            )
        else:
            dados["linhas"].append(
                {
                    "data": data,
                    "tipo": "resgate",
                    "valor": -liquido,
                    "descricao": "Resgate Rende Fácil (valor líquido)",
                }
            )
            for tipo, valor, texto in (
                ("rendimento", rend, "Rendimento do resgate"),
                ("ir", -ir, "IR sobre o resgate"),
                ("iof", -iof, "IOF sobre o resgate"),
            ):
                if valor:
                    dados["linhas"].append(
                        {
                            "data": data,
                            "tipo": tipo,
                            "valor": valor,
                            "descricao": f"{texto} Rende Fácil",
                        }
                    )
    if dados["inicio"] is None or dados["fim"] is None:
        raise ErroLeitura("não achei o saldo anterior e o saldo final do Rende Fácil.")
    return _conferir(dados)


def _ler_cdb(textos):  # noqa: C901
    dados = {"tipo": "cdb", "conta": "", "inicio": None, "fim": None, "linhas": []}
    fim_periodo = None
    produto = ""
    for t in textos:
        m = re.match(r"^Período (\d{2}/\d{2}/\d{4}) a (\d{2}/\d{2}/\d{4})", t)
        if m:
            fim_periodo = _data_br(m.group(2))
        m = re.match(r"^Conta (\S+)", t)
        if m and not dados["conta"]:
            dados["conta"] = m.group(1)
    if not fim_periodo:
        raise ErroLeitura("não achei o período do extrato do CDB.")

    def data_de(ddmm):
        dia, mes = (int(x) for x in ddmm.split("/"))
        ano = fim_periodo.year - (1 if mes > fim_periodo.month else 0)
        return datetime.date(ano, mes, dia)

    blocos, atual = [], None
    for t in textos:
        if t.startswith("SALDO NOS ULTIMOS"):
            break
        if re.match(r"^BB (CDB|RDB|Reaplic)", t):
            produto = t.strip()
            continue
        m = re.match(
            r"^(\d{2}/\d{2}) (Saldo anterior|Saldo final|Resgate|Aplica\S*|Rendimento "
            r"mensal)",
            t,
        )
        if m:
            atual = {
                "data": data_de(m.group(1)),
                "hist": m.group(2),
                "produto": produto,
                "v": {},
            }
            blocos.append(atual)
            continue
        m = re.match(r"^valor (.+?) (" + RE_VALOR + r")$", t)
        if m and atual is not None:
            atual["v"][m.group(1).strip()] = valor_br(m.group(2))

    for b in blocos:
        v, hist, nome = b["v"], b["hist"], b["produto"] or "CDB"
        if hist == "Saldo anterior":
            dados["inicio"] = (dados["inicio"] or 0.0) + v.get("capital", 0.0)
        elif hist == "Saldo final":
            dados["fim"] = (dados["fim"] or 0.0) + v.get("capital", 0.0)
        elif hist.startswith("Aplica"):
            dados["linhas"].append(
                {
                    "data": b["data"],
                    "tipo": "aplicacao",
                    "valor": v.get("líquido") or v.get("capital", 0.0),
                    "descricao": f"Aplicação {nome}",
                }
            )
        elif hist == "Resgate":
            juros = v.get("juros até mês ant", 0.0) + v.get("juros no mês", 0.0)
            ir = abs(v.get("IR", 0.0))
            dados["linhas"].append(
                {
                    "data": b["data"],
                    "tipo": "resgate",
                    "valor": -v.get("líquido", 0.0),
                    "descricao": f"Resgate {nome} (valor líquido)",
                }
            )
            if ir:
                dados["linhas"].append(
                    {
                        "data": b["data"],
                        "tipo": "ir",
                        "valor": -ir,
                        "descricao": f"IR sobre o resgate {nome}",
                    }
                )
            if juros:
                dados["linhas"].append(
                    {
                        "data": b["data"],
                        "tipo": "rendimento",
                        "valor": round(juros, 2),
                        "descricao": f"Rendimento do resgate {nome} "
                        f"(juros até o mês anterior + juros no mês)",
                    }
                )
        # "Rendimento mensal": não entra (correção do saldo aplicado).
    if dados["inicio"] is None or dados["fim"] is None:
        raise ErroLeitura("não achei o saldo anterior e o saldo final do CDB.")
    return _conferir(dados)


def _tokens(chars):
    """Palavras da linha com a posição: [(texto, x_meio)]."""
    out, palavra, x0, ult = [], "", None, None
    for c0, c1, t in chars:
        if ult is not None and c0 - ult > 1.2:
            out.append((palavra, (x0 + ult) / 2))
            palavra, x0 = "", None
        if x0 is None:
            x0 = c0
        palavra += t
        ult = c1
    if palavra:
        out.append((palavra, (x0 + ult) / 2))
    return out


def _ler_fundos(chars, textos):  # noqa: C901
    dados = {"tipo": "fundos", "conta": "", "inicio": None, "fim": None, "linhas": []}
    for t in textos:
        m = re.match(r"^Conta (\S+)", t)
        if m and not dados["conta"]:
            dados["conta"] = m.group(1)
    # Posição de cada coluna pelo cabeçalho: Valor | Valor IR | Prej. Comp. | Valor IOF
    colunas = None
    for c in chars:
        t = _texto(c)
        if t.startswith("Data Histórico Valor"):
            toks = _tokens(c)
            pos = {}
            for i, (x, meio) in enumerate(toks):
                if x == "Valor" and i + 1 < len(toks) and toks[i + 1][0] == "IR":
                    pos["ir"] = (meio + toks[i + 1][1]) / 2
                elif x == "Valor" and i + 1 < len(toks) and toks[i + 1][0] == "IOF":
                    pos["iof"] = (meio + toks[i + 1][1]) / 2
                elif (
                    x == "Valor"
                    and "valor" not in pos
                    and (i + 1 >= len(toks) or toks[i + 1][0] not in ("IR", "IOF"))
                ):
                    pos["valor"] = meio
                elif x == "Prej.":
                    pos["prej"] = meio
                elif x == "Quantidade":
                    pos["cotas"] = meio
            if {"valor", "ir", "iof"} <= set(pos):
                colunas = pos
            break
    if not colunas:
        raise ErroLeitura("não achei o cabeçalho das colunas do extrato de fundos.")

    nome_fundo = next(
        (t.split(" - CNPJ")[0] for t in textos if " - CNPJ:" in t), "Fundo"
    )
    ultima_data = None
    for c in chars:
        t = _texto(c)
        m = re.match(
            r"^(\d{2}/\d{2}/\d{4}) (Saldo anterior|Saldo "
            r"Atual|Resgate|Aplicação|Aplicacao)",
            t,
        )
        if not m:
            continue
        data, hist = _data_br(m.group(1)), m.group(2)
        ultima_data = data
        valores = {}
        for x, meio in _tokens(c):
            if not re.fullmatch(r"[\d.]+,\d{2}", x):
                continue  # cotas (6 casas) e textos ficam de fora
            coluna = min(
                (k for k in ("valor", "ir", "prej", "iof") if k in colunas),
                key=lambda k: abs(colunas[k] - meio),
            )
            valores.setdefault(coluna, valor_br(x))
        if hist == "Saldo anterior":
            dados["inicio"] = valores.get("valor", 0.0)
        elif hist == "Saldo Atual":
            dados["fim"] = valores.get("valor", 0.0)
        elif hist.startswith("Aplica"):
            dados["linhas"].append(
                {
                    "data": data,
                    "tipo": "aplicacao",
                    "valor": valores.get("valor", 0.0),
                    "descricao": f"Aplicação {nome_fundo}",
                }
            )
        else:
            dados["linhas"].append(
                {
                    "data": data,
                    "tipo": "resgate",
                    "valor": -valores.get("valor", 0.0),
                    "descricao": f"Resgate {nome_fundo}",
                }
            )
            if valores.get("ir"):
                dados["linhas"].append(
                    {
                        "data": data,
                        "tipo": "ir",
                        "valor": -valores["ir"],
                        "descricao": f"IR sobre o resgate {nome_fundo}",
                    }
                )
            if valores.get("iof"):
                dados["linhas"].append(
                    {
                        "data": data,
                        "tipo": "iof",
                        "valor": -valores["iof"],
                        "descricao": f"IOF sobre o resgate {nome_fundo}",
                    }
                )
    rendimento = next(
        (
            valor_br(m.group(1))
            for t in textos
            for m in [re.match(r"^Rendimento Bruto \(\+\) (" + RE_VALOR + r")$", t)]
            if m
        ),
        0.0,
    )
    if rendimento and ultima_data:
        dados["linhas"].append(
            {
                "data": ultima_data,
                "tipo": "rendimento",
                "valor": rendimento,
                "descricao": f"Rendimento bruto do mês {nome_fundo}",
            }
        )
    if dados["inicio"] is None or dados["fim"] is None:
        raise ErroLeitura("não achei o saldo anterior e o saldo atual do fundo.")
    return _conferir(dados)


# --------------------------------------------------------------- cartão
def ler_fatura_xlsx(conteudo):
    """xlsx da fatura do cartão BB (App/Internet Banking)."""
    if load_workbook is None:
        raise ErroLeitura("biblioteca openpyxl não encontrada.")
    ws = load_workbook(io.BytesIO(conteudo), read_only=True, data_only=True).active
    linhas_xlsx = [
        [("" if c is None else str(c)) for c in row[:4]]
        for row in ws.iter_rows(values_only=True)
    ]
    cab = {r[0].strip(): r[1].strip() for r in linhas_xlsx[:9] if r and r[0]}
    if "Data Vencimento" not in cab or "Cartao" not in cab:
        raise ErroLeitura("não parece o xlsx da fatura do cartão do BB.")
    vencimento = _data_br(cab["Data Vencimento"])
    cartao = re.sub(r"\D", "", cab["Cartao"])[-4:]
    dados = {
        "tipo": "cartao",
        "conta": cartao,
        "vencimento": vencimento,
        "inicio": 0.0,
        "fim": -valor_br(cab.get("Valor Total", "0")),
        "linhas": [],
    }
    secao_cartao = ""
    for col_data, desc, _moeda, valor in (
        r + [""] * (4 - len(r)) for r in linhas_xlsx[9:]
    ):
        desc_limpa = " ".join(desc.split())
        m = re.search(r"Cartão N\. (\d+)", desc_limpa)
        if m:
            secao_cartao = m.group(1)
            continue
        if desc_limpa.upper().startswith("SALDO FATURA ANTERIOR"):
            dados["inicio"] = -valor_br(valor)
            continue
        if desc_limpa.startswith("***") and dados["linhas"]:
            dados["linhas"][-1]["descricao"] += f" ({desc_limpa.strip('* ').strip()})"
            continue
        if not re.fullmatch(r"\d{2}/\d{2}", col_data.strip()) or not valor.strip():
            continue  # títulos de seção, subtotais, cotação do dólar
        dia, mes = (int(x) for x in col_data.strip().split("/"))
        ano = vencimento.year - (1 if mes > vencimento.month else 0)
        v = valor_br(valor)
        if "PGTO DEBITO CONTA" in desc_limpa.upper():
            tipo = "pagamento"
        elif desc_limpa.upper().startswith("IOF"):
            tipo = "iof_cartao"
        else:
            tipo = "compra"
        if secao_cartao and tipo == "compra":
            desc_limpa = f"{desc_limpa} — cartão {secao_cartao}"
        dados["linhas"].append(
            {
                "data": datetime.date(ano, mes, dia),
                "tipo": tipo,
                "valor": -v,
                "descricao": desc_limpa,
            }
        )
    return _conferir(dados)
