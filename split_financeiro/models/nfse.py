# pylint: disable=consider-merging-classes-inherited
"""Importador de XML de NFS-e (Padrão Nacional) e vínculo com a Equipe Folha.

A leitura ignora o namespace e procura as tags pelo nome (layout do Ambiente de
Dados Nacional): nNFSe, dhEmi, dCompet, emit/prest, toma, vServ, vLiq e as
retenções (tpRetISSQN/vISSQN, vRetIRRF, vRetCP, vRetCSLL e PIS/COFINS retidos).
"""

import base64
import itertools
import re
from datetime import date
from xml.etree import ElementTree

from odoo import _, api, fields, models
from odoo.exceptions import UserError

CONTAS_RETENCAO = {"ISS": "211600", "IRRF": "211700", "PCC": "211800", "INSS": "211900"}
ROTULO_RETENCAO = {
    "ISS": "ISS retido",
    "IRRF": "IRRF",
    "PCC": "PIS/COFINS/CSLL",
    "INSS": "INSS",
}


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _achar(no, *caminho):
    """Primeiro elemento com esse caminho de nomes (em qualquer profundidade)."""
    if no is None:
        return None
    alvo = caminho[0]
    for el in no.iter():
        if _local(el.tag) == alvo:
            if len(caminho) == 1:
                return el
            achado = _achar(el, *caminho[1:])
            if achado is not None:
                return achado
    return None


def _texto(no, *caminho):
    el = _achar(no, *caminho)
    return (el.text or "").strip() if el is not None and el.text else ""


def _num(texto):
    try:
        return (
            round(float(str(texto).replace(",", ".")), 2)
            if texto not in (None, "")
            else 0.0
        )
    except ValueError:
        return 0.0


def _data(texto):
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", texto or "")
    return date(int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else False


def _digitos(texto):
    return re.sub(r"\D", "", texto or "")


def _ou(*nos):
    # Element sem filhos é "falso" em Python: comparar com None, não usar "or".
    for no in nos:
        if no is not None:
            return no
    return None


def ler_nfse(conteudo):
    raiz = ElementTree.fromstring(conteudo)
    inf = _ou(_achar(raiz, "infNFSe"), raiz)
    dps = _ou(_achar(raiz, "infDPS"), raiz)
    prest = _ou(_achar(dps, "prest"), _achar(inf, "emit"))
    toma = _achar(dps, "toma")
    doc = (  # noqa: E731
        lambda no: _digitos(_texto(no, "CNPJ") or _texto(no, "CPF"))
        if no is not None
        else ""
    )
    bruto = _num(_texto(dps, "vServPrest", "vServ") or _texto(raiz, "vServ"))
    ret = {}
    if _texto(dps, "tpRetISSQN") == "2":
        ret["ISS"] = _num(_texto(inf, "valores", "vISSQN") or _texto(raiz, "vISSQN"))
    ret["IRRF"] = _num(_texto(dps, "vRetIRRF"))
    ret["INSS"] = _num(_texto(dps, "vRetCP"))
    pcc = _num(_texto(dps, "vRetCSLL"))
    if _texto(dps, "tpRetPisCofins") == "1":
        pcc += _num(_texto(dps, "vPis")) + _num(_texto(dps, "vCofins"))
    ret["PCC"] = round(pcc, 2)
    ret = {k: v for k, v in ret.items() if v > 0.004}
    liquido = _num(_texto(inf, "valores", "vLiq") or _texto(raiz, "vLiq")) or round(
        bruto - sum(ret.values()), 2
    )
    chave = ""
    if inf is not None:
        chave = inf.attrib.get("Id", "")
    return {
        "chave": chave or f"{doc(prest)}-{_texto(inf, 'nNFSe')}",
        "numero": _texto(inf, "nNFSe") or _texto(dps, "nDPS"),
        "emissao": _data(_texto(dps, "dhEmi") or _texto(inf, "dhProc")),
        "competencia": _data(_texto(dps, "dCompet")),
        "cnpj_prestador": doc(prest),
        "nome_prestador": (_texto(prest, "xNome") if prest is not None else "")
        or _texto(inf, "emit", "xNome"),
        "cnpj_tomador": doc(toma),
        "valor_bruto": bruto,
        "valor_liquido": liquido,
        "retencoes": ret,
        "descricao": _texto(dps, "xDescServ"),
        "codigo_tributacao": _texto(dps, "cTribNac"),
    }


def texto_retencoes(ret, bruto):
    partes = []
    for k, v in ret.items():
        pct = f" {v / bruto * 100:.2f}%".replace(".", ",") if bruto else ""
        partes.append(
            f"{ROTULO_RETENCAO[k]}{pct}: R$ "
            + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        )
    return " · ".join(partes)


class SplitNfse(models.Model):
    _name = "split.nfse"
    _description = "Nota fiscal recebida (NFS-e)"
    _inherit = ["mail.thread"]
    _order = "emissao desc, id desc"

    name = fields.Char("Nº NF", readonly=True)
    chave = fields.Char(readonly=True, index=True)
    emissao = fields.Date("Emissão", readonly=True)
    competencia = fields.Date("Competência", readonly=True)
    cnpj_prestador = fields.Char("CNPJ/CPF do prestador", readonly=True)
    nome_prestador = fields.Char("Prestador", readonly=True)
    cnpj_tomador = fields.Char("CNPJ do tomador", readonly=True)
    valor_bruto = fields.Float("Bruto", digits=(16, 2), readonly=True)
    valor_liquido = fields.Float("Líquido", digits=(16, 2), readonly=True)
    ret_iss = fields.Float("ISS retido", digits=(16, 2), readonly=True)
    ret_irrf = fields.Float("IRRF", digits=(16, 2), readonly=True)
    ret_pcc = fields.Float("PIS/COFINS/CSLL", digits=(16, 2), readonly=True)
    ret_inss = fields.Float("INSS", digits=(16, 2), readonly=True)
    retencoes = fields.Char("Retenções", readonly=True)
    descricao = fields.Text("Descrição do serviço", readonly=True)
    codigo_tributacao = fields.Char("Código de tributação", readonly=True)
    arquivo = fields.Binary("XML", attachment=True, readonly=True)
    arquivo_nome = fields.Char(readonly=True)
    estado = fields.Selection(
        [
            ("vinculada", "Vinculada"),
            ("escolher", "Escolher linha"),
            ("sem_linha", "Sem linha na folha"),
            ("manual", "Registrada à mão"),
        ],
        "Situação",
        readonly=True,
        tracking=True,
        index=True,
    )
    motivo = fields.Text(readonly=True)
    candidatas_ids = fields.Many2many(
        "split.folha.linha",
        "split_nfse_candidata_rel",
        "nfse_id",
        "linha_id",
        "Linhas possíveis",
    )
    linha_ids = fields.Many2many(
        "split.folha.linha",
        "split_nfse_linha_rel",
        "nfse_id",
        "linha_id",
        "Linhas vinculadas",
        readonly=True,
    )
    move_id = fields.Many2one("account.move", "Conta a pagar", readonly=True)

    _sql_constraints = [("chave_uniq", "unique(chave)", "Essa nota já foi importada.")]

    def _ret_dict(self):
        return {
            k: v
            for k, v in (
                ("ISS", self.ret_iss),
                ("IRRF", self.ret_irrf),
                ("PCC", self.ret_pcc),
                ("INSS", self.ret_inss),
            )
            if v > 0.004
        }

    # --- procurar linhas da folha -----------------------------------------
    def _split_meses_ok(self):
        """Mês anterior, o mesmo e o seguinte à competência e à emissão."""
        meses = set()
        for d in (self.competencia, self.emissao):
            if not d:
                continue
            for delta in (-1, 0, 1):
                m = d.month + delta
                a = d.year + (m > 12) - (m < 1)
                meses.add((a, (m - 1) % 12 + 1))
        return meses

    def _split_empresa_tomadora(self):
        return (
            self.env["res.company"]
            .sudo()
            .search([])
            .filtered(lambda c: _digitos(c.vat) == self.cnpj_tomador)[:1]
        )

    def _split_motivo_linha(self, lin, meses_ok, empresa):
        if lin.status not in ("liberado", "email"):
            return (
                f"{lin.mes} · {lin.budget} · R$ {lin.valor_bruto:,.2f}: status "
                f"{dict(lin._fields['status'].selection).get(lin.status)}"
            )
        if lin.na_fila:
            return f"{lin.mes} · {lin.budget}: na fila (mês congelado)"
        if not (lin.data_mes and (lin.data_mes.year, lin.data_mes.month) in meses_ok):
            return f"{lin.mes} · {lin.budget}: mês fora do período da nota"
        if lin.tomador_id and _digitos(lin.cnpj_tomador) != self.cnpj_tomador:
            return f"{lin.mes} · {lin.budget}: outro tomador ({lin.tomador_id.name})"
        if not lin.tomador_id and not empresa:
            return (
                f"{lin.mes} · {lin.budget}: o CNPJ do tomador da nota não é de nenhuma "
                f"empresa no Odoo"
            )
        return (
            f"{lin.mes} · {lin.budget}: valor R$ {lin.valor_bruto:,.2f} (a nota é R$ "
            f"{self.valor_bruto:,.2f})"
        )

    def _split_candidatas(self):
        self.ensure_one()
        Linha = self.env["split.folha.linha"]
        linhas = Linha.search(
            [("status", "in", ("liberado", "email")), ("na_fila", "=", False)]
        )
        meses_ok = self._split_meses_ok()
        empresa = self._split_empresa_tomadora()
        return linhas.filtered(
            lambda lin: _digitos(lin.cnpj_prestador) == self.cnpj_prestador
            and (
                _digitos(lin.cnpj_tomador) == self.cnpj_tomador
                or (not lin.tomador_id and empresa)
            )
            and lin.data_mes
            and (lin.data_mes.year, lin.data_mes.month) in meses_ok
        )

    def _split_procurar(self):
        for nf in self:
            cands = nf._split_candidatas()
            if not cands:
                outras = (
                    self.env["split.folha.linha"]
                    .search([("status", "!=", "cancelado")])
                    .filtered(
                        lambda lin, nf=nf: _digitos(lin.cnpj_prestador)
                        == nf.cnpj_prestador
                    )
                )
                if not outras:
                    motivo = (
                        "Nenhuma linha na Equipe Folha com o CNPJ/CPF deste prestador. "
                        "Confira o CPF/CNPJ no cadastro do colaborador."
                    )
                else:
                    meses_ok, empresa = (
                        nf._split_meses_ok(),
                        nf._split_empresa_tomadora(),
                    )
                    motivo = "Linhas deste prestador que não serviram: " + " | ".join(
                        nf._split_motivo_linha(lin, meses_ok, empresa)
                        for lin in outras[:8]
                    )
                nf.write(
                    {
                        "estado": "sem_linha",
                        "motivo": motivo,
                        "candidatas_ids": [(6, 0, outras.ids)],
                    }
                )
                continue
            combos = []
            lista = list(cands)[:12]
            for n in range(1, min(len(lista), 6) + 1):
                for combo in itertools.combinations(lista, n):
                    if (
                        abs(sum(lin.valor_bruto for lin in combo) - nf.valor_bruto)
                        < 0.015
                    ):
                        combos.append(combo)
            # Regra: a folha é do mesmo mês da nota. Mês vizinho só como exceção.
            ref = nf.competencia or nf.emissao
            mesmo_mes = [
                c
                for c in combos
                if ref
                and all(
                    lin.data_mes
                    and (lin.data_mes.year, lin.data_mes.month) == (ref.year, ref.month)
                    for lin in c
                )
            ]
            if len(mesmo_mes) == 1:
                combos = mesmo_mes
            if len(combos) == 1:
                nf._split_vincular(self.env["split.folha.linha"].concat(*combos[0]))
            else:
                motivo = (
                    "Mais de uma combinação de linhas fecha com o valor da nota."
                    if combos
                    else "Nenhuma linha (ou soma de linhas) bate com o valor da nota."
                )
                nf.write(
                    {
                        "estado": "escolher",
                        "motivo": motivo,
                        "candidatas_ids": [(6, 0, cands.ids)],
                    }
                )

    def action_vincular_escolhidas(self):
        self.ensure_one()
        escolhidas = self.candidatas_ids
        if not escolhidas:
            raise UserError(
                _(
                    "Deixe na lista 'Linhas possíveis' só as linhas desta nota e "
                    "clique em "
                    "Vincular."
                )
            )
        if abs(sum(escolhidas.mapped("valor_bruto")) - self.valor_bruto) > 0.015:
            raise UserError(
                _("A soma das linhas escolhidas não bate com o valor bruto da nota.")
            )
        self._split_vincular(escolhidas)

    def action_procurar_de_novo(self):
        self.filtered(lambda n: n.estado in ("escolher", "sem_linha"))._split_procurar()

    def action_criar_conta(self):
        """Nota vinculada que ficou sem conta a pagar (faltava a conta bancária)."""
        for nf in self.filtered(lambda n: n.estado == "vinculada" and not n.move_id):
            move = self.env["split.folha.linha"]._split_criar_conta_da_nota(
                nf.linha_ids,
                numero=nf.name,
                emissao=nf.emissao,
                competencia=nf.competencia,
                retencoes=nf._ret_dict(),
                anexo=(nf.arquivo, nf.arquivo_nome),
            )
            if move:
                nf.write({"move_id": move.id, "motivo": False})

    # --- vincular e criar a conta a pagar ---------------------------------
    def _split_vincular(self, linhas):
        self.ensure_one()
        empresa = self._split_empresa_tomadora()
        if empresa:
            linhas.filtered(lambda lin: not lin.tomador_id).write(
                {"tomador_id": empresa.id}
            )
        ret = self._ret_dict()
        texto = texto_retencoes(ret, self.valor_bruto)
        fator = (self.valor_liquido / self.valor_bruto) if self.valor_bruto else 1.0
        for lin in linhas:
            lin.write(
                {
                    "status": "nf",
                    "nf_numero": self.name,
                    "nf_emissao": self.emissao,
                    "nf_competencia": self.competencia,
                    "valor_liquido": round(lin.valor_bruto * fator, 2),
                    "retencoes": texto,
                }
            )
        move = self.env["split.folha.linha"]._split_criar_conta_da_nota(
            linhas,
            numero=self.name,
            emissao=self.emissao,
            competencia=self.competencia,
            retencoes=ret,
            anexo=(self.arquivo, self.arquivo_nome),
        )
        avisos = []
        ref = self.competencia or self.emissao
        outro_mes = linhas.filtered(
            lambda lin: ref
            and lin.data_mes
            and (lin.data_mes.year, lin.data_mes.month) != (ref.year, ref.month)
        )
        if outro_mes:
            meses = "jan fev mar abr mai jun jul ago set out nov dez".split()
            rotulo = f"{meses[ref.month - 1]}.{ref.year}"
            texto_aviso = (
                f"NF de {rotulo} vinculada à folha de "
                f"{', '.join(sorted(set(outro_mes.mapped('mes'))))}: "
                "confira (adiantamento?)."
            )
            avisos.append(texto_aviso)
            for lin in outro_mes:
                lin.message_post(body=texto_aviso)
                lin.obs = ((lin.obs + " · ") if lin.obs else "") + texto_aviso
        if not move:
            avisos.append(
                "Falta a conta bancária na Equipe Folha: escolha e clique em Criar "
                "conta a pagar."
            )
        self.write(
            {
                "estado": "vinculada",
                "linha_ids": [(6, 0, linhas.ids)],
                "move_id": move.id if move else False,
                "motivo": " ".join(avisos) or False,
            }
        )
        if avisos:
            self.message_post(body=" ".join(avisos))


class SplitFolhaLinhaNota(models.Model):
    _inherit = "split.folha.linha"

    nf_liquido_manual = fields.Float(
        "Líquido (nota manual)",
        digits=(16, 2),
        help="Preencha só se a nota tiver retenção.",
    )

    def action_nf_manual(self):
        """Nota só em PDF: registra com os dados digitados na linha."""
        for lin in self:
            if not (lin.nf_numero and lin.nf_emissao):
                raise UserError(f"{lin.nome}: preencha o Nº NF e a emissão antes.")
            if lin.status not in ("liberado", "email"):
                raise UserError(f"{lin.nome}: a linha precisa estar liberada.")
            liquido = lin.nf_liquido_manual or lin.valor_bruto
            ret = {}
            if liquido < lin.valor_bruto - 0.004:
                ret["IRRF"] = round(
                    lin.valor_bruto - liquido, 2
                )  # ajuste depois na conta, se for outro imposto
            lin.write(
                {
                    "status": "nf",
                    "valor_liquido": liquido,
                    "retencoes": texto_retencoes(ret, lin.valor_bruto) if ret else "",
                }
            )
            self._split_criar_conta_da_nota(
                lin,
                numero=lin.nf_numero,
                emissao=lin.nf_emissao,
                competencia=lin.nf_competencia or lin.nf_emissao,
                retencoes=ret,
            )

    @api.model
    def _split_criar_conta_da_nota(
        self, linhas, numero, emissao, competencia, retencoes, anexo=None
    ):
        """Uma conta a pagar por nota, na empresa do pagador (= tomador)."""
        duplicadas = linhas.filtered(
            lambda lin: lin.caixa_id and lin.caixa_id.vinculado_odoo
        )
        if duplicadas:
            raise UserError(
                _(
                    "Possível duplicidade: no site, estas linhas estão vinculadas a um "
                    "pagamento "
                    "já lançado no Odoo (aba ODOO):\n"
                )
                + "\n".join(
                    f"- {lin.nome or lin.caixa_id.descricao}" for lin in duplicadas
                )
            )
        ja = linhas.filtered("move_id")
        if ja:
            ja.move_id.message_post(
                body=f"NF {numero} vinculada a esta conta (já existia)."
            )
            return ja.move_id[:1]
        faltando = linhas.filtered(
            lambda lin: not lin.journal_id or lin.tomador_diferente
        )
        if faltando:
            for lin in faltando:
                lin.message_post(
                    body=_(
                        "Nota recebida, mas a conta a pagar não foi criada: "
                        "falta a conta bancária ou o tomador é diferente do pagador."
                    )
                )
            return False
        empresa = linhas[0].journal_id.company_id
        Conta = self.env["account.account"].with_company(empresa)
        diario = self.env["account.journal"].search(
            [("company_id", "=", empresa.id), ("type", "=", "purchase")], limit=1
        )
        itens = []
        dados_site = {}
        for lin in linhas:
            rec = lin.caixa_id
            conta = (
                rec.account_id if rec and rec.account_id else diario.default_account_id
            )
            # Contrato e serviço vêm do site (e não mudam no Odoo).
            dados_site = (
                rec._split_dados_do_site()
                if rec
                else {"split_justificativa_id": lin.justificativa_id.id or False}
            )
            itens.append(
                (
                    0,
                    0,
                    {
                        "name": lin.rubrica or lin.servico or lin.nome,
                        "account_id": conta.id,
                        "price_unit": lin.valor_bruto,
                        "quantity": 1,
                        "analytic_distribution": {str(lin.budget_id.id): 100}
                        if lin.budget_id
                        else False,
                        "tax_ids": [(6, 0, [])],
                        "split_despesa_site_id": rec.id if rec else False,
                        **dados_site,
                    },
                )
            )
        for chave, valor in (retencoes or {}).items():
            conta = Conta.search(
                [
                    ("company_ids", "in", empresa.id),
                    ("code", "=", CONTAS_RETENCAO[chave]),
                ],
                limit=1,
            )
            if not conta:
                continue
            # Retenção: copia justificativa, contrato e serviço da linha principal.
            rec0 = linhas[0].caixa_id
            copia = (
                rec0._split_dados_do_site()
                if rec0
                else {"split_justificativa_id": linhas[0].justificativa_id.id or False}
            )
            itens.append(
                (
                    0,
                    0,
                    {
                        "name": f"Retenção {ROTULO_RETENCAO[chave]} - NF {numero}",
                        "account_id": conta.id,
                        "price_unit": -valor,
                        "quantity": 1,
                        "tax_ids": [(6, 0, [])],
                        **copia,
                    },
                )
            )
        rec0 = linhas[0].caixa_id
        vencimento = rec0._split_vencimento() if rec0 else False
        vals = {
            "move_type": "in_invoice",
            "company_id": empresa.id,
            "journal_id": diario.id,
            "partner_id": linhas[0].partner_id.id,
            "ref": f"NFS-e {numero}",
            "invoice_date": emissao,
            "date": competencia or emissao,
            "split_origem": "site",
            "invoice_line_ids": itens,
        }
        if vencimento:
            vals.update(
                invoice_date_due=vencimento, split_vencimento_original=vencimento
            )
        move = self.env["account.move"].with_company(empresa).sudo().create(vals)
        if anexo and anexo[0]:
            self.env["ir.attachment"].sudo().create(
                {
                    "name": anexo[1] or f"NFS-e {numero}.xml",
                    "datas": anexo[0],
                    "res_model": "account.move",
                    "res_id": move.id,
                }
            )
        linhas.write({"move_id": move.id})
        for lin in linhas.filtered("caixa_id"):
            lin.caixa_id.with_context(split_do_site=True).sudo().write(
                {"move_id": move.id}
            )
        return move


class SplitNfseImport(models.TransientModel):
    _name = "split.nfse.import"
    _description = "Importar XML de NFS-e"

    arquivos = fields.Many2many("ir.attachment", string="XML das notas", required=True)
    resultado = fields.Text(readonly=True)

    def action_importar(self):
        self.ensure_one()
        Nfse = self.env["split.nfse"]
        cont = {"vinculada": 0, "escolher": 0, "sem_linha": 0}
        erros, repetidas = [], 0
        for anexo in self.arquivos:
            try:
                dados = ler_nfse(base64.b64decode(anexo.datas))
            except Exception as erro:  # XML inválido ou de outro layout
                erros.append(f"- {anexo.name}: não consegui ler ({erro})")
                continue
            if not dados["cnpj_prestador"] or not dados["valor_bruto"]:
                erros.append(f"- {anexo.name}: não parece uma NFS-e do padrão nacional")
                continue
            if Nfse.search_count([("chave", "=", dados["chave"])]):
                repetidas += 1
                continue
            ret = dados["retencoes"]
            nf = Nfse.create(
                {
                    "name": dados["numero"],
                    "chave": dados["chave"],
                    "emissao": dados["emissao"],
                    "competencia": dados["competencia"],
                    "cnpj_prestador": dados["cnpj_prestador"],
                    "nome_prestador": dados["nome_prestador"],
                    "cnpj_tomador": dados["cnpj_tomador"],
                    "valor_bruto": dados["valor_bruto"],
                    "valor_liquido": dados["valor_liquido"],
                    "ret_iss": ret.get("ISS", 0),
                    "ret_irrf": ret.get("IRRF", 0),
                    "ret_pcc": ret.get("PCC", 0),
                    "ret_inss": ret.get("INSS", 0),
                    "retencoes": texto_retencoes(ret, dados["valor_bruto"]),
                    "descricao": dados["descricao"],
                    "codigo_tributacao": dados["codigo_tributacao"],
                    "arquivo": anexo.datas,
                    "arquivo_nome": anexo.name,
                }
            )
            nf._split_procurar()
            cont[nf.estado] = cont.get(nf.estado, 0) + 1
        linhas = [
            f"{cont['vinculada']} nota(s) vinculada(s) e com conta a pagar criada.",
            f"{cont['escolher']} nota(s) para escolher a linha (abra 'Notas fiscais "
            f"recebidas').",
            f"{cont['sem_linha']} nota(s) sem linha na Equipe Folha.",
        ]
        if repetidas:
            linhas.append(f"{repetidas} nota(s) já tinham sido importadas.")
        if erros:
            linhas.append("\nNão lidas:\n" + "\n".join(erros[:30]))
        self.resultado = "\n".join(linhas)
        return {
            "type": "ir.actions.act_window",
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "new",
            "name": "Importação concluída",
        }
