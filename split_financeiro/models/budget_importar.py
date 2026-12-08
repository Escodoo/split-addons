# pylint: disable=consider-merging-classes-inherited
"""Listas iniciais, migração dos budgets antigos e importação da planilha RECEITAS.

- _split_semear_opcoes: cria as opções das listas (só as que faltam).
- _split_migrar_budgets: preenche os campos novos a partir das colunas antigas
  (situação, unidade, tipo, budget geral) e reconhece os departamentos pelo
  nome (26-ADM -> ano 2026, departamento ADM). Só preenche o que está vazio.
- split.budget.importar: lê a planilha RECEITAS (abas GERADOR, DEPARTAMENTOS e
  VERBA_DPTOS), preenche os budgets que já existem (pelo nome) e mostra uma
  conferência do que não casou. Não renomeia nenhum budget.
"""

import base64
import io
import logging
import re
from datetime import date, datetime

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from .budget_projetos import DEPARTAMENTO, G_TODOS, PROJETO, _chave

_logger = logging.getLogger(__name__)

OPCOES_INICIAIS = {
    "objeto": [
        "SERIE",
        "FILME",
        "CURTA",
        "GAME",
        "CLIPE",
        "SOCIAL",
        "PACK",
        "LOCALIZ",
        "CURSO",
        "PROMO",
        "TEASER",
        "MEDIA",
        "ESPECIAL",
        "ANIMA",
        "SERIE_GAME",
        "MASTER",
        "DESENV",
        "PILOTO",
        "DISTR",
        "PESQUISA",
        "BIBLIA",
        "TESTE",
        "EPS",
    ],
    "classificacao": [
        "Servico Nacional",
        "Servico Internacional",
        "Gerenciamento",
        "Incentivado",
        "Venda de cursos - Nacional",
        "Venda de cursos - Internacional",
        "Venda de projetos - Nacional",
        "Venda de projetos - Internacional",
        "Licenciamento - Nacional",
        "Licenciamento - Internacional",
    ],
    "unidade": ["ANIMAFULL", "ESTUDIO", "GAMES", "HOLDING", "INSTITUTO", "PRODUTORA"],
    "budget_geral": ["ANIMAFULL", "ESTUDIO", "GAMES", "INSTITUTO", "PI", "PRODUTORA"],
    "departamento": [
        "ADM",
        "ANIMAFULL",
        "COMERCIAL",
        "CONTROLADORIA",
        "ESTUDIO",
        "GAMES",
        "GENTE_GESTAO",
        "INSTITUTO",
        "MARKETING",
        "PI",
        "PRODUTORA",
        "SOCIOS",
    ],
    "etapa": [
        "1. EM NEGOCIAÇÃO",
        "2. ELABORANDO ESTIMATIVA",
        "3. AGUARDANDO RESPOSTA",
        "4. PRIMEIRO PLANEJAMENTO",
        "5. TRABALHO FECHADO",
        "6. CONTRATO FEITO",
        "7. EM PRODUÇÃO",
        "8. CONCLUÍDO",
    ],
    "caixa": ["LIVRE", "APROVISIONADO", "USA", "CA", "APORTE", "GERENCIAMENTO"],
}
# Aba PERFIS DOS PROJETOS (tabela PERFIL / %): % do custo de produção
PERFIS_INICIAIS = [
    ("JOBS", 0.25),
    ("PEQUENO", 0.35),
    ("MÉDIO", 0.40),
    ("GRANDE", 0.45),
    ("USA", 0.55),
    ("AUTORAL PEQUENO", 1.0),
    ("AUTORAL MÉDIO", 1.0),
    ("AUTORAL GRANDE", 1.0),
    ("FOMENTO", 0.50),
    ("BRODAGEM", 0.75),
    ("VALOR DE CUSTO", 0.85),
    ("INVESTIMENTO", 0.95),
    ("GERENCIAMENTO", 1.0),
    ("INCENTIVADO", 1.0),
    ("PERSONALIZADO", 0.10),
]

RE_DEPTO = re.compile(r"^(\d{2})-(.+)$")
SEM_VALOR = {"", "--", "NONE", "#N/A", "#REF!"}

# Empresas do Brasil que faltam (dados tirados das notas fiscais de cada uma)
EMPRESAS_BR = [
    {
        "name": "Split Animation LTDA",
        "vat": "09.551.843/0001-50",
        "im": "0.433.106-0",
        "street": "Rua Santa Clara, 431",
        "street2": "Bloco 1, apto 503 - Copacabana",
        "city": "Rio de Janeiro",
        "zip": "22041-902",
        "uf": "RJ",
    },
    {
        "name": "Split Service Producoes Audiovisuais LTDA",
        "vat": "48.826.878/0001-07",
        "im": "7.534.542-0",
        "street": "Rua Wanderley, 941",
        "street2": "Sala 01 - Perdizes",
        "city": "São Paulo",
        "zip": "05011-001",
        "uf": "SP",
    },
    {
        "name": "Split Criacoes Audiovisuais LTDA",
        "vat": "17.811.379/0001-12",
        "im": "4.710.808-8",
        "street": "Rua Wanderley, 947",
        "street2": "Perdizes",
        "city": "São Paulo",
        "zip": "05011-001",
        "uf": "SP",
    },
    {
        "name": "Instituto de Inovacao Split",
        "vat": "54.508.123/0001-67",
        "im": "1.299.183-0",
        "street": "Rua Miguel Mota, 332",
        "street2": "Res 9 - Vila Canero",
        "city": "São Paulo",
        "zip": "03191-110",
        "uf": "SP",
    },
]


def _valor_br(valor):
    """1234.5 -> 1.234,50"""
    return f"{valor or 0:,.2f}".replace(",", "#").replace(".", ",").replace("#", ".")


def _texto(valor):
    if valor is None or valor is False:
        return ""
    if isinstance(valor, float) and valor.is_integer():
        valor = int(valor)
    texto = str(valor).strip()
    return "" if texto.upper() in SEM_VALOR else texto


def _data(valor):
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    texto = _texto(valor)
    for formato in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(texto[:10], formato).date()
        except ValueError:
            continue
    return False


def _numero(valor):
    if isinstance(valor, int | float):
        return float(valor)
    texto = _texto(valor).replace("R$", "").replace(" ", "")
    if not texto:
        return None
    if "," in texto:
        texto = texto.replace(".", "").replace(",", ".")
    try:
        return float(texto)
    except ValueError:
        return None


class AccountAnalyticAccount(models.Model):
    _inherit = "account.analytic.account"

    @api.model
    def _split_semear_opcoes(self):
        Opcao = self.env["split.budget.opcao"].sudo().with_context(active_test=False)
        for tipo, nomes in OPCOES_INICIAIS.items():
            for ordem, nome in enumerate(nomes, start=1):
                if not Opcao.search_count([("tipo", "=", tipo), ("name", "=", nome)]):
                    Opcao.create({"tipo": tipo, "name": nome, "sequence": ordem * 10})
        for ordem, (nome, pct) in enumerate(PERFIS_INICIAIS, start=1):
            if not Opcao.search_count([("tipo", "=", "perfil"), ("name", "=", nome)]):
                Opcao.create(
                    {
                        "tipo": "perfil",
                        "name": nome,
                        "sequence": ordem * 10,
                        "pct_custo": pct,
                    }
                )
        return True

    @api.model
    def _split_opcao(self, tipo, nome, criar=True):
        """Opção da lista pelo nome (sem diferenciar
        acento/maiúscula); cria se faltar.
        """
        nome = _texto(nome)
        if not nome:
            return self.env["split.budget.opcao"]
        Opcao = self.env["split.budget.opcao"].sudo().with_context(active_test=False)
        chave = _chave(nome)
        for opcao in Opcao.search([("tipo", "=", tipo)]):
            if _chave(opcao.name) == chave:
                return opcao
        if not criar:
            return Opcao.browse()
        return Opcao.create({"tipo": tipo, "name": nome, "sequence": 900})

    @api.model
    def _split_migrar_budgets(self):
        """Campos novos a partir das colunas antigas (só o que estiver vazio)."""
        contas = self.sudo().with_context(active_test=False, split_sem_calculo=True)
        validos = {s for s, _r in self._fields["split_status"].selection}
        for conta in contas.search([("split_natureza", "in", (PROJETO, DEPARTAMENTO))]):
            vals = {}
            situacao = _texto(conta.split_situacao).upper()
            if not conta.split_status and situacao in validos:
                vals["split_status"] = situacao
            if not conta.split_unidade_id and _texto(conta.split_unid_negocio):
                vals["split_unidade_id"] = self._split_opcao(
                    "unidade", conta.split_unid_negocio
                ).id
            if conta.split_natureza == PROJETO:
                if not conta.split_classificacao_id and _texto(conta.split_tipo):
                    vals["split_classificacao_id"] = self._split_opcao(
                        "classificacao", conta.split_tipo
                    ).id
                if not conta.split_budget_geral_id and _texto(conta.split_budget_geral):
                    vals["split_budget_geral_id"] = self._split_opcao(
                        "budget_geral", conta.split_budget_geral
                    ).id
                if not conta.split_chances:
                    vals["split_chances"] = "0"
            else:
                achado = RE_DEPTO.match((conta.name or "").strip())
                if achado and not conta.split_depto_id:
                    vals["split_ano"] = str(2000 + int(achado.group(1)))
                    vals["split_depto_id"] = self._split_opcao(
                        "departamento", achado.group(2)
                    ).id
                    vals["split_nome_livre"] = False
                elif not achado and not conta.split_depto_id:
                    vals["split_nome_livre"] = True
            if vals:
                conta.write(vals)
        # status dos departamentos pelo ano
        self._split_atualizar_valores()
        return True

    @api.model
    def _split_criar_empresas_br(self):
        """Cria as empresas do Brasil que faltam (pelo
        CNPJ). Não mexe nas que existem.
        """
        admin = self.env.ref("base.user_admin", raise_if_not_found=False)
        if admin and "@" not in (admin.login or ""):
            # Base nova (ex.: testes automáticos): o admin ainda não tem o e-mail
            # do Workspace, então as empresas não podem ser criadas agora.
            _logger.info("Split: base nova, empresas do Brasil não criadas.")
            return True
        Empresa = self.env["res.company"].sudo()
        brasil = self.env.ref("base.br", raise_if_not_found=False)
        real = self.env.ref("base.BRL", raise_if_not_found=False)
        criadas = []
        for dados in EMPRESAS_BR:
            numeros = re.sub(r"\D", "", dados["vat"])
            existe = (
                Empresa.with_context(active_test=False)
                .search([])
                .filtered(lambda e: re.sub(r"\D", "", e.vat or "") == numeros)  # noqa: B023
            )
            if existe:
                if not existe[0].split_inscricao_municipal:
                    existe[0].split_inscricao_municipal = dados["im"]
                continue
            estado = brasil and self.env["res.country.state"].sudo().search(
                [("country_id", "=", brasil.id), ("code", "=", dados["uf"])], limit=1
            )
            try:
                with self.env.cr.savepoint():
                    self._split_criar_empresa(Empresa, dados, brasil, estado, real)
                    self.env.flush_all()
            except Exception as e:  # nunca trava a atualização do módulo
                _logger.warning("Split: não criei a empresa %s: %s", dados["name"], e)
                continue
            criadas.append(dados["name"])
        if criadas:
            _logger.info("Split: empresas criadas: %s", ", ".join(criadas))
        return True

    @api.model
    def _split_criar_empresa(self, Empresa, dados, brasil, estado, real):
        Empresa.create(
            {
                "name": dados["name"],
                "vat": dados["vat"],
                "split_inscricao_municipal": dados["im"],
                "street": dados["street"],
                "street2": dados["street2"],
                "city": dados["city"],
                "zip": dados["zip"],
                "country_id": brasil.id if brasil else False,
                "state_id": estado.id if estado else False,
                "currency_id": real.id if real else self.env.company.currency_id.id,
            }
        )


class SplitBudgetImportar(models.TransientModel):
    _name = "split.budget.importar"
    _description = "Importar a planilha RECEITAS nos budgets"

    arquivo = fields.Binary("Planilha RECEITAS (.xlsx)", required=True)
    nome_arquivo = fields.Char()
    criar_faltantes = fields.Boolean(
        "Criar os budgets que não existem no Odoo",
        help="Desmarcado (recomendado na primeira vez): só preenche os budgets que já "
        "existem "
        "e lista os que faltam na conferência.",
    )
    parcelas = fields.Boolean(
        "Trazer as parcelas (aba CADASTRO DE FATURAMENTO)",
        default=True,
        help="Cria ou atualiza as parcelas de cada projeto (pelo número). Preenche "
        "também o valor "
        "total e as margens dos projetos que estão vazios.",
    )
    orcamentos = fields.Boolean(
        "Trazer o orçamento mensal dos departamentos (aba VERBA_DPTOS)", default=True
    )
    modo = fields.Selection(
        [
            ("tudo", "Preencher os budgets com a planilha"),
            (
                "parcelas",
                "Só atualizar as parcelas (aba CADASTRO DE FATURAMENTO; não mexe em "
                "mais nada)",
            ),
            (
                "depara",
                "Só montar o de-para de clientes e responsáveis "
                "(não mexe em mais nada)",
            ),
        ],
        "O que fazer",
        default="tudo",
        required=True,
        help="Só o de-para: lê a coluna Cliente do GERADOR e a coluna Responsavel de "
        "DEPARTAMENTOS, guarda o texto em cada budget e monta a lista do de-para. "
        "Nenhum outro campo dos budgets é alterado.",
    )
    resultado = fields.Html("Conferência", readonly=True, sanitize=False)
    feito = fields.Boolean()

    # ------------------------------------------------------------------
    def _ler(self):
        try:
            import openpyxl
        except ImportError as e:
            raise UserError(_("Falta a biblioteca openpyxl no Odoo.")) from e
        try:
            livro = openpyxl.load_workbook(
                io.BytesIO(base64.b64decode(self.arquivo)),
                read_only=True,
                data_only=True,
            )
        except Exception as e:
            raise UserError(_("Não consegui abrir a planilha: %s", e)) from e
        abas = {}
        for aba in livro.worksheets:
            linhas = [
                r
                for r in aba.iter_rows(values_only=True)
                if any(v not in (None, "") for v in r)
            ]
            abas[aba.title] = linhas
        return abas

    @staticmethod
    def _aba(abas, comeco):
        for nome, linhas in abas.items():
            if _chave(nome).startswith(_chave(comeco)):
                return linhas
        return None

    @staticmethod
    def _dicionarios(linhas):
        cab = [_chave(_texto(c)) for c in linhas[0]]
        saida = []
        for r in linhas[1:]:
            d = {}
            for i, nome in enumerate(cab):
                if nome and nome not in d:
                    d[nome] = r[i] if i < len(r) else None
            saida.append(d)
        return saida

    def _cliente(self, nome):
        """Cliente pelo de-para (se já escolhido) ou pelo nome/razão social exatos."""
        return self.env["split.budget.depara"]._split_resolver("cliente", nome)

    def _pessoa(self, nome):
        """Responsável pelo de-para (se já escolhido) ou pelo nome."""
        return self.env["split.budget.depara"]._split_resolver("responsavel", nome)

    # ------------------------------------------------------------------
    def action_importar(self):  # noqa: C901
        self.ensure_one()
        if not (self.env.su or self.env.user.has_group(G_TODOS)):
            raise AccessError(_("Só o financeiro importa a planilha."))
        abas = self._ler()
        Conta = self.env["account.analytic.account"].with_context(active_test=False)
        plano = Conta._split_plano_budgets()
        if not plano:
            raise UserError(_('Não encontrei o plano analítico "Budgets".'))
        todos = {
            (_chave(c.name)): c
            for c in Conta.sudo().search([("plan_id", "child_of", plano.id)])
        }

        avisos = {
            "projetos_faltam": [],
            "nome_diferente": [],
            "cliente": [],
            "departamentos_faltam": [],
            "responsavel": [],
            "orcamento": [],
            "outros": [],
        }
        cont = {"projetos": 0, "criados": 0, "departamentos": 0, "meses": 0}

        if self.modo == "parcelas":
            faturamento = self._aba(abas, "CADASTRO DE FATURAMENTO")
            if not faturamento:
                raise UserError(
                    _('A planilha não tem a aba "CADASTRO DE FATURAMENTO".')
                )
            mudancas = []
            self._importar_parcelas(faturamento, todos, cont, avisos, mudancas=mudancas)
            self.write(
                {
                    "resultado": self._montar_conferencia_parcelas(
                        cont, avisos, mudancas
                    ),
                    "feito": True,
                }
            )
            return {
                "type": "ir.actions.act_window",
                "res_model": self._name,
                "res_id": self.id,
                "view_mode": "form",
                "target": "new",
                "name": _("Conferência da importação"),
            }

        # ---------------- GERADOR (projetos) ----------------
        gerador = self._aba(abas, "GERADOR")
        if not gerador:
            raise UserError(
                _('A planilha não tem a aba "[GERADOR] NOMES DE PROJETOS OFICIAIS".')
            )
        chances_validas = {"0", "10", "50", "80", "99", "100"}
        for linha in self._dicionarios(gerador):
            nome = _texto(linha.get("NOME OFICIAL"))
            if not nome:
                continue
            cliente_txt = _texto(linha.get("CLIENTE"))
            if self.modo == "depara":
                conta = todos.get(_chave(nome))
                if conta:
                    conta.sudo().with_context(split_sem_calculo=True).write(
                        {"split_cliente_planilha": cliente_txt or False}
                    )
                    self._cliente(cliente_txt)
                    cont["projetos"] += 1
                continue
            ano = _texto(linha.get("ANO"))
            vals = {
                "split_natureza": PROJETO,
                "split_cliente_aprova": _texto(linha.get("CLIENTE QUE APROVA"))
                or False,
                "split_cliente_paga": _texto(linha.get("CLIENTE QUE PAGA")) or False,
                "split_sigla": _texto(linha.get("PROJETO")) or False,
                "split_numero_objeto": _texto(linha.get("NUMERO")) or False,
                "split_projeto": _texto(linha.get("NOME DO PROJETO COMPLETO")) or False,
            }
            if ano.isdigit():
                vals["split_ano"] = str(2000 + int(ano)) if len(ano) <= 2 else ano
            objeto = _texto(linha.get("OBJETO"))
            if objeto:
                vals["split_objeto_id"] = Conta._split_opcao("objeto", objeto).id
            status = _texto(linha.get("STATUS")).upper()
            if status in dict(Conta._fields["split_status"].selection):
                vals["split_status"] = status
            chances = _numero(linha.get("CHANCES"))
            if chances is not None:
                texto = str(int(round(chances * 100 if chances <= 1 else chances)))
                if texto in chances_validas:
                    vals["split_chances"] = texto
            inicio = _data(linha.get("INICIO"))
            if inicio:
                vals["split_data_inicio"] = inicio
            link = _texto(linha.get("LINK"))
            planilha = (
                link if link.startswith("http") else _texto(linha.get("PLANILHA"))
            )
            if planilha:
                vals["split_planilha"] = planilha
            for campo, tipo, coluna in (
                ("split_perfil_id", "perfil", "PERFIL"),
                ("split_classificacao_id", "classificacao", "CLASSIFICACAO"),
                ("split_unidade_id", "unidade", "UNID. NEGOCIO"),
                ("split_budget_geral_id", "budget_geral", "NOME GERAL"),
            ):
                valor = _texto(linha.get(coluna))
                if valor:
                    vals[campo] = Conta._split_opcao(tipo, valor).id
            vals["split_cliente_planilha"] = cliente_txt or False
            cliente = self._cliente(cliente_txt)
            if cliente:
                vals["partner_id"] = cliente.id
            elif cliente_txt:
                avisos["cliente"].append((nome, cliente_txt))

            conta = todos.get(_chave(nome))
            if not conta:
                if not self.criar_faltantes:
                    avisos["projetos_faltam"].append(nome)
                    continue
                vals["split_nome_livre"] = True
                conta = Conta.create(dict(vals, name=nome))
                cont["criados"] += 1
            # nome montado pelas partes bate com o nome atual? Se não, o nome fica
            # "fora do padrão" (não muda) e entra na conferência.
            juntos = dict(conta._split_valores_atuais(), **vals)
            juntos["split_nome_livre"] = False
            gerado = Conta._split_nome_gerado(juntos)
            vals["split_nome_livre"] = gerado != conta.name
            if gerado and gerado != conta.name:
                avisos["nome_diferente"].append((conta.name, gerado))
            vals.pop("name", None)
            conta.sudo().with_context(split_sem_calculo=True).write(vals)
            conta._split_sincronizar_textos()
            cont["projetos"] += 1

        # ---------------- DEPARTAMENTOS ----------------
        deptos = self._aba(abas, "DEPARTAMENTOS")
        if deptos:
            for linha in self._dicionarios(deptos):
                nome = _texto(linha.get("NOME"))
                if not nome:
                    continue
                conta = todos.get(_chave(nome))
                resp_txt = _texto(linha.get("RESPONSAVEL"))
                if self.modo == "depara":
                    if conta:
                        conta.sudo().with_context(split_sem_calculo=True).write(
                            {"split_responsavel_planilha": resp_txt or False}
                        )
                        self._pessoa(resp_txt)
                        cont["departamentos"] += 1
                    continue
                achado = RE_DEPTO.match(nome)
                if not conta:
                    if not (self.criar_faltantes and achado):
                        avisos["departamentos_faltam"].append(nome)
                        continue
                    conta = Conta.create(
                        {
                            "name": nome,
                            "split_natureza": DEPARTAMENTO,
                            "split_nome_livre": True,
                        }
                    )
                    cont["criados"] += 1
                vals = {"split_natureza": DEPARTAMENTO}
                if achado:
                    vals["split_ano"] = str(2000 + int(achado.group(1)))
                    depto = Conta._split_opcao(
                        "departamento", achado.group(2), criar=False
                    )
                    if depto:
                        vals["split_depto_id"] = depto.id
                        vals["split_nome_livre"] = False
                    else:
                        vals["split_nome_livre"] = True
                        avisos["outros"].append(
                            _(
                                '%(n)s: "%(d)s" não está na lista de departamentos '
                                "(o nome ficou como está).",
                                n=nome,
                                d=achado.group(2),
                            )
                        )
                unidade = _texto(linha.get("UNID. NEGOCIO"))
                if unidade:
                    vals["split_unidade_id"] = Conta._split_opcao("unidade", unidade).id
                link = _texto(linha.get("LINK"))
                if link.startswith("http"):
                    vals["split_planilha"] = link
                vals["split_responsavel_planilha"] = resp_txt or False
                responsavel = self._pessoa(resp_txt)
                if responsavel:
                    vals["split_responsavel_id"] = responsavel.id
                elif resp_txt:
                    avisos["responsavel"].append((nome, resp_txt))
                conta.sudo().with_context(split_sem_calculo=True).write(vals)
                conta._split_sincronizar_textos()
                cont["departamentos"] += 1

        # ---------------- CADASTRO DE FATURAMENTO (parcelas) ----------------
        faturamento = (
            self._aba(abas, "CADASTRO DE FATURAMENTO")
            if self.parcelas and self.modo == "tudo"
            else None
        )
        if faturamento:
            self._importar_parcelas(faturamento, todos, cont, avisos)

        # ---------------- VERBA_DPTOS (orçamento mensal) ----------------
        verbas = (
            self._aba(abas, "VERBA_DPTOS")
            if self.orcamentos and self.modo == "tudo"
            else None
        )
        if verbas:
            Orc = self.env["split.budget.orcamento"].sudo()
            for linha in self._dicionarios(verbas):
                nome = _texto(linha.get("NOME"))
                mes = _data(linha.get("DATA"))
                valor = _numero(linha.get("VALOR"))
                if not (nome and mes and valor is not None):
                    continue
                conta = todos.get(_chave(nome))
                if not conta:
                    avisos["orcamento"].append(nome)
                    continue
                mes = mes.replace(day=1)
                obs_partes = []
                moeda = _texto(linha.get("MOEDA"))
                if moeda:
                    obs_partes.append(
                        f"{moeda} {_texto(linha.get('VALOR (OUTRA MOEDA)'))} "
                        f"x {_texto(linha.get('CAMBIO'))}"
                    )
                if _texto(linha.get("OBS")):
                    obs_partes.append(_texto(linha.get("OBS")))
                existe = Orc.search(
                    [("budget_id", "=", conta.id), ("mes", "=", mes)], limit=1
                )
                dados = {"valor": valor, "obs": " | ".join(obs_partes) or False}
                if existe:
                    existe.write(dados)
                else:
                    Orc.create(dict(dados, budget_id=conta.id, mes=mes))
                cont["meses"] += 1

        self.write({"resultado": self._montar_conferencia(cont, avisos), "feito": True})
        return {
            "type": "ir.actions.act_window",
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "new",
            "name": _("Conferência da importação"),
        }

    def _importar_parcelas(self, linhas, todos, cont, avisos, mudancas=None):  # noqa: C901
        """Parcelas da aba CADASTRO DE FATURAMENTO (uma linha por parcela).

        Com `mudancas` (modo "Só atualizar as parcelas"): não mexe no projeto
        (moeda, margens, valor total, quantidade), grava só o que mudou e anota
        cada mudança (valor antigo → novo) para a conferência."""
        so_parcelas = mudancas is not None
        Conta = self.env["account.analytic.account"]
        Parcela = self.env["split.budget.parcela"].sudo()
        por_budget = {}
        for linha in self._dicionarios(linhas):
            nome = _texto(linha.get("CLIENTE / PROJETO"))
            achado = re.fullmatch(r"(?i)parcela\s*(\d+)", _texto(linha.get("PARCELA")))
            if not nome or not achado:
                continue
            por_budget.setdefault(nome, []).append((int(achado.group(1)), linha))
        for nome, itens in por_budget.items():
            conta = todos.get(_chave(nome))
            if not conta:
                avisos.setdefault("parcelas_sem_budget", []).append(
                    f"{nome} ({len(itens)} parcelas)"
                )
                continue
            if conta.split_natureza != PROJETO:
                avisos["outros"].append(
                    _("%s não é projeto: parcelas ignoradas.", nome)
                )
                continue
            conta = conta.sudo()
            em_dolar = any((_numero(lin.get("DOLAR")) or 0) > 0 for _n, lin in itens)
            vals_conta = {}
            if so_parcelas and em_dolar and not conta.split_moeda:
                avisos["outros"].append(
                    _(
                        "%s: a planilha está em dólar, mas o projeto está sem moeda "
                        "estrangeira. Parcelas não atualizadas.",
                        nome,
                    )
                )
                continue
            if em_dolar and not conta.split_moeda:
                vals_conta["split_moeda"] = "USD"
            moeda = vals_conta.get("split_moeda") or conta.split_moeda
            # margens: CP da planilha; produção 5% (ou o que couber); contribuição o
            # resto
            if not conta.split_mc_pct and not conta.split_mp_pct:
                cps = [
                    _numero(lin.get("CP"))
                    for _n, lin in itens
                    if _numero(lin.get("CP")) is not None
                ]
                if cps:
                    cp = min(max(cps[0], 0), 1)
                    mp = min(0.05, round(1 - cp, 6))
                    vals_conta.update(
                        {"split_mp_pct": mp, "split_mc_pct": round(1 - cp - mp, 6)}
                    )
            total_moeda = total_reais = 0.0
            existentes = {
                p.numero: p
                for p in Parcela.search(
                    [("budget_id", "=", conta.id), ("extra", "=", False)]
                )
            }
            maior = 0
            for numero, lin in itens:
                maior = max(maior, numero)
                dolar = _numero(lin.get("DOLAR")) or 0
                estimado = _numero(lin.get("VALOR EST.")) or 0
                recebido = _numero(lin.get("VALOR REC.")) or 0
                pago = _texto(lin.get("STATUS PAG")).upper() == "RECEBIDO"
                dados = {
                    "budget_id": conta.id,
                    "extra": False,
                    "numero": numero,
                    "data_prevista": _data(lin.get("DATA")) or False,
                    "situacao": "recebida" if pago else "pendente",
                    "valor_recebido_reais": recebido if pago else 0,
                    "data_recebimento": (
                        _data(lin.get("DATA EXTRAT."))
                        or _data(lin.get("DATA"))
                        or False
                    )
                    if pago
                    else False,
                }
                caixa = _texto(lin.get("CAIXA"))
                if caixa:
                    dados["caixa_id"] = Conta._split_opcao("caixa", caixa).id
                classif = _texto(lin.get("CLASSIFICACAO"))
                if classif:
                    dados["classificacao_id"] = Conta._split_opcao(
                        "classificacao", classif
                    ).id
                if moeda:
                    dados["valor_moeda"] = dolar
                    dados["valor_recebido_moeda"] = dolar if pago else 0
                    total_moeda += dolar
                else:
                    dados["valor_previsto_reais"] = (
                        recebido if pago and recebido else estimado
                    )
                    total_reais += dados["valor_previsto_reais"]
                if so_parcelas:
                    parcela = existentes.get(numero)
                    if parcela and parcela._split_bloqueada_importacao():
                        avisos["outros"].append(
                            _(
                                "%(b)s %(p)s: parcela conciliada, não foi alterada.",
                                b=conta.name,
                                p=parcela.rotulo,
                            )
                        )
                        continue
                    if parcela:
                        diferencas = self._split_diferencas(parcela, dados)
                        if diferencas:
                            parcela.write({k: dados[k] for k, _a, _n in diferencas})
                            mudancas.append((conta.name, parcela.rotulo, diferencas))
                    else:
                        parcela = Parcela.create(dados)
                        mudancas.append((conta.name, parcela.rotulo, None))
                elif numero in existentes:
                    existentes[numero].write(dados)
                else:
                    Parcela.create(dados)
                cont["parcelas"] = cont.get("parcelas", 0) + 1
            if so_parcelas:
                vals_conta = {}
            elif not conta.split_qtd_parcelas or conta.split_qtd_parcelas < maior:
                vals_conta["split_qtd_parcelas"] = maior
            if moeda and not conta.split_valor_moeda and not so_parcelas:
                vals_conta["split_valor_moeda"] = round(total_moeda, 2)
            if not moeda and not conta.split_valor_reais and not so_parcelas:
                vals_conta["split_valor_reais"] = round(total_reais, 2)
            if vals_conta:
                conta.write(vals_conta)
            if abs(conta.split_falta_distribuir) >= 0.05:
                avisos.setdefault("parcelas_diferenca", []).append(
                    f"{conta.name}: {conta.split_moeda or 'R$'} "
                    f"{conta.split_falta_distribuir:,.2f}"
                )

    @staticmethod
    def _split_diferencas(parcela, dados):
        """[(campo, antes, depois)] dos campos que a planilha muda nesta parcela."""
        saida = []
        for campo, novo in dados.items():
            if campo in ("budget_id", "extra", "numero"):
                continue
            atual = parcela[campo]
            definicao = parcela._fields[campo]
            if definicao.type == "many2one":
                if (atual.id or False) != (novo or False):
                    novo_txt = (
                        parcela.env[definicao.comodel_name].browse(novo).display_name
                        if novo
                        else "—"
                    )
                    saida.append((campo, atual.display_name or "—", novo_txt))
            elif definicao.type == "float":
                if round(atual or 0, 2) != round(novo or 0, 2):
                    saida.append((campo, _valor_br(atual), _valor_br(novo)))
            elif definicao.type == "selection":
                if (atual or False) != (novo or False):
                    nomes = dict(definicao._description_selection(parcela.env))
                    saida.append((campo, nomes.get(atual, "—"), nomes.get(novo, "—")))
            elif definicao.type == "date":
                novo = fields.Date.to_date(novo) if novo else False
                if (atual or False) != (novo or False):
                    saida.append(
                        (
                            campo,
                            atual.strftime("%d/%m/%Y") if atual else "—",
                            novo.strftime("%d/%m/%Y") if novo else "—",
                        )
                    )
            elif (atual or False) != (novo or False):
                saida.append((campo, atual or "—", novo or "—"))
        return saida

    def _montar_conferencia_parcelas(self, cont, avisos, mudancas):
        Parcela = self.env["split.budget.parcela"]
        alteradas = [m for m in mudancas if m[2]]
        novas = [m for m in mudancas if not m[2]]
        html = Markup("<p><b>%s</b></p>") % _(
            "Parcelas lidas: %(l)s · alteradas: %(a)s · novas: %(n)s · sem mudança: "
            "%(s)s.",
            l=cont.get("parcelas", 0),
            a=len(alteradas),
            n=len(novas),
            s=cont.get("parcelas", 0) - len(alteradas) - len(novas),
        )
        if alteradas:
            itens = Markup("")
            for budget, rotulo, diferencas in alteradas:
                partes = Markup("; ").join(
                    Markup("%s: %s → <b>%s</b>")
                    % (Parcela._fields[c].string, antes, depois)
                    for c, antes, depois in diferencas
                )
                itens += Markup("<li>%s %s — %s</li>") % (budget, rotulo, partes)
            html += Markup("<h4>%s</h4><ul>%s</ul>") % (
                _("Parcelas alteradas (antes → depois)"),
                itens,
            )
        if novas:
            itens = Markup("").join(
                Markup("<li>%s %s</li>") % (b, r) for b, r, _d in novas
            )
            html += Markup("<h4>%s</h4><ul>%s</ul>") % (_("Parcelas novas"), itens)
        for chave, titulo in (
            ("parcelas_sem_budget", _("Parcelas de budgets que não existem no Odoo")),
            (
                "parcelas_diferenca",
                _("Projetos em que a soma das parcelas é diferente " "do valor total"),
            ),
            ("outros", _("Outros avisos")),
        ):
            itens = avisos.get(chave) or []
            if itens:
                corpo = Markup("").join(Markup("<li>%s</li>") % i for i in itens)
                html += Markup("<h4>%s (%s)</h4><ul>%s</ul>") % (
                    titulo,
                    len(itens),
                    corpo,
                )
        return html

    def _montar_conferencia(self, cont, avisos):
        def lista(titulo, itens, explica):
            if not itens:
                return Markup("")
            corpo = Markup("").join(Markup("<li>%s</li>") % item for item in itens)
            return Markup("<h4>%s (%s)</h4><p>%s</p><ul>%s</ul>") % (
                titulo,
                len(itens),
                explica,
                corpo,
            )

        html = Markup("<p><b>%s</b></p>") % _(
            "Projetos preenchidos: %(p)s · departamentos: %(d)s · meses de orçamento: "
            "%(m)s · "
            "budgets criados: %(c)s.",
            p=cont["projetos"],
            d=cont["departamentos"],
            m=cont["meses"],
            c=cont["criados"],
        )
        html += lista(
            _("Projetos da planilha que não existem no Odoo"),
            avisos["projetos_faltam"],
            _(
                "Nada foi feito com eles. Se forem budgets de verdade, importe de novo "
                'marcando "Criar os budgets que não existem".'
            ),
        )
        html += lista(
            _("Nome no Odoo diferente do nome montado pelas partes"),
            [Markup("%s → montado: %s") % (a, b) for a, b in avisos["nome_diferente"]],
            _(
                'O nome NÃO foi trocado: o budget ficou marcado como "Nome fora do '
                'padrão". '
                "Corrija as partes ou desmarque a opção para o Odoo usar o nome "
                "montado."
            ),
        )
        Depara = self.env["split.budget.depara"].sudo()
        faltam_cli = Depara.search(
            [("tipo", "=", "cliente"), ("partner_id", "=", False)]
        )
        faltam_resp = Depara.search(
            [("tipo", "=", "responsavel"), ("partner_id", "=", False)]
        )
        html += lista(
            _("Clientes ainda sem cadastro no de-para"),
            [Markup('"%s" (%s projetos)') % (d.texto, d.qtd) for d in faltam_cli],
            _(
                "Escolha o cadastro de cada texto em Configuração › De-para de "
                "clientes. "
                "O cadastro precisa ser do tipo Cliente. Ao escolher, todos os "
                "projetos com "
                "aquele texto recebem o cliente."
            ),
        )
        html += lista(
            _("Responsáveis ainda sem cadastro no de-para"),
            [Markup('"%s" (%s departamentos)') % (d.texto, d.qtd) for d in faltam_resp],
            _("Escolha o cadastro em Configuração › De-para de responsáveis."),
        )
        html += lista(
            _("Departamentos da planilha que não existem no Odoo"),
            avisos["departamentos_faltam"],
            _("Nada foi feito com eles."),
        )
        html += lista(
            _("Orçamento de budgets que não existem no Odoo"),
            sorted(set(avisos["orcamento"])),
            _("Esses meses não foram importados."),
        )
        if cont.get("parcelas"):
            html += Markup("<p><b>%s</b></p>") % _(
                "Parcelas importadas ou atualizadas: %s.", cont["parcelas"]
            )
        html += lista(
            _("Parcelas de budgets que não existem no Odoo"),
            avisos.get("parcelas_sem_budget", []),
            _("Essas parcelas não foram importadas."),
        )
        html += lista(
            _("Projetos em que a soma das parcelas é diferente do valor total"),
            avisos.get("parcelas_diferenca", []),
            _(
                "Positivo: falta distribuir; negativo: as parcelas passam do total. "
                "O projeto fica com a faixa vermelha até ser acertado."
            ),
        )
        html += lista(_("Outros avisos"), avisos["outros"], "")
        return html


class SplitBudgetDepara(models.Model):
    """De-para entre o texto da planilha RECEITAS e o cadastro financeiro.

    Cada texto diferente aparece uma vez. Ao escolher o cadastro, todos os budgets
    com aquele texto recebem o cliente (projetos) ou o responsável (departamentos).
    Fica guardado: numa próxima importação o Odoo já usa a escolha."""

    _name = "split.budget.depara"
    _description = "De-para da planilha RECEITAS (clientes e responsáveis)"
    _order = "tipo, texto"

    tipo = fields.Selection(
        [("cliente", "Cliente"), ("responsavel", "Responsável")],
        required=True,
        index=True,
    )
    texto = fields.Char("Texto na planilha", required=True, readonly=True)
    chave = fields.Char(index=True, readonly=True)
    partner_id = fields.Many2one(
        "res.partner", "Cadastro financeiro", ondelete="set null"
    )
    automatico = fields.Boolean(
        "Achado pelo Odoo",
        readonly=True,
        help="O Odoo encontrou o cadastro sozinho. Confira e troque se estiver errado.",
    )
    qtd = fields.Integer("Budgets com este texto", compute="_compute_qtd")

    _sql_constraints = [
        ("tipo_chave_uniq", "unique(tipo, chave)", "Este texto já está no de-para.")
    ]

    def _split_budgets(self):
        """Budgets cujo texto da planilha é o deste de-para."""
        self.ensure_one()
        campo = (
            "split_cliente_planilha"
            if self.tipo == "cliente"
            else "split_responsavel_planilha"
        )
        contas = (
            self.env["account.analytic.account"]
            .sudo()
            .with_context(active_test=False)
            .search([(campo, "!=", False)])
        )
        return contas.filtered(lambda c: _chave(c[campo]) == self.chave)

    def _compute_qtd(self):
        for linha in self:
            linha.qtd = len(linha._split_budgets()) if linha.chave else 0

    def _conferir(self):
        if not (self.env.su or self.env.user.has_group(G_TODOS)):
            raise AccessError(_("Só o financeiro mexe no de-para."))

    @api.constrains("partner_id", "tipo")
    def _check_tipo(self):
        for linha in self.filtered("partner_id"):
            tipo = linha.partner_id.split_tipo_contato
            if linha.tipo == "cliente" and tipo != "cliente":
                raise UserError(
                    _(
                        '"%(p)s" não é do tipo Cliente. Mude o tipo de contato no '
                        "cadastro "
                        "financeiro antes de escolher.",
                        p=linha.partner_id.name,
                    )
                )
            if linha.tipo == "responsavel" and tipo not in ("colaborador", "socio"):
                raise UserError(
                    _('"%(p)s" não é Colaborador nem Sócio.', p=linha.partner_id.name)
                )

    @api.model_create_multi
    def create(self, vals_list):
        self._conferir()
        for vals in vals_list:
            vals["chave"] = _chave(vals.get("texto"))
        linhas = super().create(vals_list)
        linhas.filtered("partner_id")._split_aplicar()
        return linhas

    def write(self, vals):
        self._conferir()
        if "partner_id" in vals and not self.env.context.get("split_automatico"):
            vals["automatico"] = False
        res = super().write(vals)
        if "partner_id" in vals:
            self._split_aplicar()
        return res

    def _split_aplicar(self):
        for linha in self:
            campo = "partner_id" if linha.tipo == "cliente" else "split_responsavel_id"
            for conta in linha._split_budgets():
                if conta[campo] != linha.partner_id:
                    conta.sudo().write({campo: linha.partner_id.id or False})

    def action_aplicar(self):
        self._conferir()
        self._split_aplicar()
        return True

    # ------------------------------------------------------------------
    @api.model
    def _split_achar(self, tipo, texto):
        """Procura o cadastro sozinho. Cliente: nome ou razão social iguais.
        Responsável: nome igual; senão, os cadastros cujo primeiro nome é o texto,
        desde que sejam todos da mesma pessoa (mesmo CPF vinculado) — aí fica o de
        PF."""
        chave = _chave(texto)
        Parceiro = self.env["res.partner"].sudo().with_context(active_test=False)
        if tipo == "cliente":
            for p in Parceiro.search(
                [
                    ("split_cadastro_financeiro", "=", True),
                    ("split_tipo_contato", "=", "cliente"),
                ]
            ):
                if chave in (_chave(p.name), _chave(p.split_razao_social or "")):
                    return p
            return Parceiro.browse()
        candidatos = Parceiro.search(
            [
                ("split_cadastro_financeiro", "=", True),
                ("split_tipo_contato", "in", ("colaborador", "socio")),
            ]
        )
        iguais = candidatos.filtered(lambda p: _chave(p.name) == chave)
        if len(iguais) == 1:
            return iguais
        comecam = candidatos.filtered(lambda p: _chave(p.name).split(" ")[0] == chave)
        if not comecam:
            return Parceiro.browse()

        def cpf(p):
            numeros = re.sub(r"\D", "", p.split_cpf_vinculado or "")
            return numeros or f"sem-{p.id}"

        if len({cpf(p) for p in comecam}) == 1:
            pf = comecam.filtered(lambda p: p.split_tipo_pessoa == "pf")
            return (pf or comecam).sorted("id")[:1]
        return Parceiro.browse()

    @api.model
    def _split_resolver(self, tipo, texto):
        """Cadastro do texto: o escolhido no de-para; se ainda não houver, tenta achar
        sozinho. Cria a linha do de-para se faltar."""
        texto = _texto(texto)
        if not texto:
            return self.env["res.partner"]
        chave = _chave(texto)
        linha = self.sudo().search(
            [("tipo", "=", tipo), ("chave", "=", chave)], limit=1
        )
        if linha and linha.partner_id:
            return linha.partner_id
        achado = self._split_achar(tipo, texto)
        if not linha:
            self.sudo().create(
                {
                    "tipo": tipo,
                    "texto": texto,
                    "partner_id": achado.id or False,
                    "automatico": bool(achado),
                }
            )
        elif achado:
            linha.sudo().with_context(split_automatico=True).write(
                {"partner_id": achado.id, "automatico": True}
            )
        return achado
