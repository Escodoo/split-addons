"""Integração do Odoo com o BigQuery do site Split Financeiro.

O Odoo publica, num conjunto de dados próprio (financeiro_odoo), as tabelas
que o site lê. O site não muda: quando uma tabela estiver conferida, a do
financeiro_raw passa a apontar para a do financeiro_odoo.

A conversa com o Google é feita direto pela internet (requests), sem
instalar nada no Docker: a chave da conta de serviço assina um pedido de
acesso, e o Google devolve uma senha temporária (vale 1 hora).
"""

import base64
import json
import logging
import time
import uuid
from datetime import date, datetime, timedelta

import psycopg2
import pytz
import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

# Uma publicação por vez, e no máximo ~50 s por rodada (o Odoo interrompe
# qualquer tarefa que passe de 120 s). O que não couber fica para o próximo minuto.
TRAVA_PUBLICACAO = 734211
LIMITE_SEGUNDOS = 50

API = "https://bigquery.googleapis.com/bigquery/v2"
API_UPLOAD = "https://bigquery.googleapis.com/upload/bigquery/v2"
ESCOPO = "https://www.googleapis.com/auth/bigquery"
MESES_SITE = [
    "jan",
    "fev",
    "mar",
    "abr",
    "mai",
    "jun",
    "jul",
    "ago",
    "set",
    "out",
    "nov",
    "dez",
]

# Pedidos do botão "Atualizar agora" do site (tabela no Supabase).
TABELA_PEDIDOS = "pedidos_atualizacao"
TIPO_PESSOA = {"pf": "PF", "pj": "PJ", "estrangeiro": "ESTRANGEIRO"}
TIPO_CONTATO = {
    "colaborador": "Colaborador",
    "cliente": "Cliente",
    "fornecedor": "Fornecedor",
    "socio": "Sócio",
    "outro": "Outro",
}


def _b64(dados):
    return base64.urlsafe_b64encode(dados).rstrip(b"=")


def _texto(valor):
    return str(valor).strip() if valor not in (None, False) else ""


def _data(valor):
    """Aceita as mesmas grafias que o site aceita."""
    texto = _texto(valor)[:10]
    for formato in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(texto, formato).date()
        except ValueError:
            continue
    return False


# =====================================================================
# Conversa com o BigQuery
# =====================================================================
class BigQueryCliente:
    def __init__(self, chave, projeto, local):
        self.chave = chave
        self.projeto = projeto
        self.local = local
        self._senha = None
        self._validade = 0

    # --- acesso -------------------------------------------------------
    def _token(self):
        if self._senha and time.time() < self._validade - 60:
            return self._senha
        agora = int(time.time())
        cabecalho = {"alg": "RS256", "typ": "JWT"}
        corpo = {
            "iss": self.chave["client_email"],
            "scope": ESCOPO,
            "aud": self.chave.get("token_uri") or "https://oauth2.googleapis.com/token",
            "iat": agora,
            "exp": agora + 3600,
        }
        mensagem = (
            _b64(json.dumps(cabecalho).encode())
            + b"."
            + _b64(json.dumps(corpo).encode())
        )
        privada = serialization.load_pem_private_key(
            self.chave["private_key"].encode(), password=None
        )
        assinatura = privada.sign(mensagem, padding.PKCS1v15(), hashes.SHA256())
        resposta = requests.post(
            corpo["aud"],
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": (mensagem + b"." + _b64(assinatura)).decode(),
            },
            timeout=30,
        )
        if resposta.status_code != 200:
            raise UserError(f"O Google recusou a chave: {resposta.text[:300]}")
        dados = resposta.json()
        self._senha = dados["access_token"]
        self._validade = time.time() + int(dados.get("expires_in", 3600))
        return self._senha

    def _pedir(self, metodo, url, **kwargs):
        cabecalhos = kwargs.pop("headers", {})
        cabecalhos["Authorization"] = f"Bearer {self._token()}"
        resposta = requests.request(
            metodo, url, headers=cabecalhos, timeout=120, **kwargs
        )
        if resposta.status_code >= 400:
            try:
                erro = resposta.json()["error"]["message"]
            except Exception:
                erro = resposta.text[:500]
            raise UserError(f"BigQuery: {erro}")
        return resposta.json() if resposta.content else {}

    # --- leitura ------------------------------------------------------
    def conjunto(self, conjunto):
        return self._pedir("GET", f"{API}/projects/{self.projeto}/datasets/{conjunto}")

    def consultar(self, sql):
        """Roda um SELECT e devolve uma lista de dicionários (valores em texto)."""
        resposta = self._pedir(
            "POST",
            f"{API}/projects/{self.projeto}/queries",
            json={
                "query": sql,
                "useLegacySql": False,
                "location": self.local,
                "timeoutMs": 60000,
                "maxResults": 10000,
            },
        )
        trabalho = resposta["jobReference"]["jobId"]
        while not resposta.get("jobComplete"):
            time.sleep(2)
            resposta = self._resultado(trabalho)
        campos = [c["name"] for c in resposta.get("schema", {}).get("fields", [])]
        linhas = list(resposta.get("rows", []))
        while resposta.get("pageToken"):
            resposta = self._resultado(trabalho, resposta["pageToken"])
            linhas += resposta.get("rows", [])
        return [
            {campos[i]: celula.get("v") for i, celula in enumerate(r["f"])}
            for r in linhas
        ]

    def _resultado(self, trabalho, pagina=None):
        parametros = {"location": self.local, "timeoutMs": 60000, "maxResults": 10000}
        if pagina:
            parametros["pageToken"] = pagina
        return self._pedir(
            "GET",
            f"{API}/projects/{self.projeto}/queries/{trabalho}",
            params=parametros,
        )

    # --- gravação -----------------------------------------------------
    def substituir_tabela(self, conjunto, tabela, esquema, linhas):
        """Troca todo o conteúdo da tabela de uma vez. Se falhar no meio,
        a tabela antiga continua inteira."""
        if not linhas:
            colunas = ", ".join(f"`{c['name']}` {c['type']}" for c in esquema)
            self.consultar(
                f"CREATE OR REPLACE TABLE `{self.projeto}.{conjunto}.{tabela}` "
                f"({colunas})"
            )
            return
        configuracao = {
            "configuration": {
                "load": {
                    "destinationTable": {
                        "projectId": self.projeto,
                        "datasetId": conjunto,
                        "tableId": tabela,
                    },
                    "schema": {"fields": esquema},
                    "sourceFormat": "NEWLINE_DELIMITED_JSON",
                    "writeDisposition": "WRITE_TRUNCATE",
                    "createDisposition": "CREATE_IF_NEEDED",
                }
            },
            "jobReference": {
                "projectId": self.projeto,
                "location": self.local,
                "jobId": f"odoo_{tabela}_{uuid.uuid4().hex}",
            },
        }
        dados = "\n".join(
            json.dumps(lin, ensure_ascii=False, default=str) for lin in linhas
        )
        fronteira = f"split{uuid.uuid4().hex}"
        corpo = (
            (
                f"--{fronteira}\r\nContent-Type: application/json; "
                f"charset=UTF-8\r\n\r\n"
                f"{json.dumps(configuracao)}\r\n"
                f"--{fronteira}\r\nContent-Type: application/octet-stream\r\n\r\n"
            ).encode()
            + dados.encode("utf-8")
            + f"\r\n--{fronteira}--\r\n".encode()
        )
        trabalho = self._pedir(
            "POST",
            f"{API_UPLOAD}/projects/{self.projeto}/jobs?uploadType=multipart",
            data=corpo,
            headers={"Content-Type": f"multipart/related; boundary={fronteira}"},
        )
        codigo = trabalho["jobReference"]["jobId"]
        for _tentativa in range(150):
            estado = trabalho.get("status", {})
            if estado.get("state") == "DONE":
                if estado.get("errorResult"):
                    raise UserError(f"{tabela}: {estado['errorResult'].get('message')}")
                return
            time.sleep(2)
            trabalho = self._pedir(
                "GET",
                f"{API}/projects/{self.projeto}/jobs/{codigo}",
                params={"location": self.local},
            )
        raise UserError(f"{tabela}: o BigQuery demorou demais para gravar.")


# =====================================================================
# Configuração (um registro só) e botões
# =====================================================================
class SplitBigQueryConfig(models.Model):
    _name = "split.bigquery.config"
    _description = "Integração com o BigQuery"

    name = fields.Char(default="Integração BigQuery", readonly=True)
    projeto = fields.Char(default="financeiro-503415", required=True)
    conjunto_site = fields.Char(
        "Conjunto do site",
        default="financeiro_raw",
        required=True,
        help="Onde o site lê hoje. Só é usado para descobrir o local.",
    )
    conjunto = fields.Char(
        "Conjunto do Odoo",
        default="financeiro_odoo",
        required=True,
        help="Onde o Odoo publica as tabelas.",
    )
    local = fields.Char(default="US", required=True)
    chave_arquivo = fields.Binary("Arquivo da chave (JSON)", attachment=True)
    chave_nome = fields.Char("Nome do arquivo")
    conta_servico = fields.Char("Conta de serviço", compute="_compute_conta_servico")
    pago_odoo_desde = fields.Date(
        "PAGO pelo Odoo a partir de",
        default=date(2027, 1, 1),
        help="Pagamentos a partir desta data aparecem no PAGO do site pelo Odoo; "
        "os anteriores continuam vindo do Bling. O Odoo publica todos os "
        "pagamentos (a aba ODOO do site mostra todos); esta data só evita "
        "contar em dobro nos totais do PAGO.",
    )
    categorias_odoo_desde = fields.Date(
        "Categorias do Odoo a partir de",
        default=date(2027, 1, 1),
        help="A partir desta data vale a categoria (plano de contas) do Odoo; antes, a "
        "categoria "
        "do Bling. Vai para a t_parametros e é usada na v_extrato_completo.",
    )
    publicar_automatico = fields.Boolean(
        "Publicar automaticamente",
        help="A cada 15 minutos, enquanto o Odoo estiver ligado.",
    )
    # O resultado das publicações fica num registro à parte (split.bigquery.estado),
    # gravado numa transação curta própria: assim não disputa com a sincronização
    # das despesas, que grava nesta configuração a cada minuto.
    ultima_publicacao = fields.Datetime("Última publicação", compute="_compute_estado")
    ultimo_resultado = fields.Text("Resultado", compute="_compute_estado")
    # Técnico: "impressão digital" de cada tabela na última publicação.
    # A checagem de cada minuto só publica a tabela cuja impressão mudou.
    assinaturas = fields.Text("Assinaturas publicadas", compute="_compute_estado")

    # --- Supabase: despesas do site (fase 2b) -------------------------
    supabase_url = fields.Char(
        "Endereço do Supabase", help="Ex.: https://xxxx.supabase.co"
    )
    supabase_chave = fields.Char("Chave do Supabase (service_role)")
    sincronizar_site = fields.Boolean(
        "Sincronizar despesas do site",
        help="A cada minuto, enquanto o Odoo estiver ligado.",
    )
    site_cursor = fields.Char("Última alteração lida", readonly=True)
    site_ultima_varredura = fields.Datetime(
        "Última conferência de removidas", readonly=True
    )
    site_ultima_sincronizacao = fields.Datetime("Última sincronização", readonly=True)
    site_ultimo_envio = fields.Datetime(
        "Último envio ao site",
        readonly=True,
        help="Início da última passada que mandou situação, categoria e vencimentos ao "
        "site. "
        "A passada seguinte olha só o que mudou desde então.",
    )
    site_resultado = fields.Text("Resultado da sincronização", readonly=True)

    @api.depends("chave_arquivo")
    def _compute_conta_servico(self):
        for config in self:
            try:
                config.conta_servico = (
                    config.with_context(bin_size=False)._chave().get("client_email")
                )
            except Exception:
                config.conta_servico = False

    # --- apoio --------------------------------------------------------
    def _chave(self):
        self.ensure_one()
        # A tela pede os arquivos só pelo tamanho ("1.2 Kb"); aqui precisa do conteúdo.
        arquivo = self.with_context(bin_size=False).chave_arquivo
        if not arquivo:
            raise UserError(_("Envie o arquivo JSON da chave primeiro."))
        try:
            return json.loads(base64.b64decode(arquivo))
        except Exception as erro:
            raise UserError(
                _("Esse arquivo não parece ser uma chave JSON do Google Cloud.")
            ) from erro

    def _cliente(self):
        self.ensure_one()
        return BigQueryCliente(self._chave(), self.projeto.strip(), self.local.strip())

    @api.model
    def _principal(self):
        return self.env.ref("split_financeiro.split_bigquery_config_principal")

    def _registrar(self, texto):
        self._split_estado_gravar({"ultimo_resultado": texto})

    # --- estado das publicações (transação própria) ---------------------
    def _split_estado(self):
        return self.env.ref("split_financeiro.split_bigquery_estado_principal").sudo()

    def _compute_estado(self):
        estado = self._split_estado()
        for config in self:
            config.ultima_publicacao = estado.ultima_publicacao
            config.ultimo_resultado = estado.ultimo_resultado
            config.assinaturas = estado.assinaturas

    def _split_assinaturas_guardadas(self):
        """Impressões digitais gravadas, lidas numa transação nova (vê o que a
        outra tarefa acabou de gravar)."""
        estado_id = self._split_estado().id
        with self.env.registry.cursor() as cr:
            cr.execute(
                "SELECT assinaturas FROM split_bigquery_estado WHERE id = %s",
                [estado_id],
            )
            linha = cr.fetchone()
        try:
            return json.loads((linha and linha[0]) or "{}")
        except ValueError:
            return {}

    def _split_estado_gravar(self, vals, publicadas=None, zerar=False):
        """Grava o resultado numa transação curta e separada (repete se outra
        tarefa gravou no mesmo instante). As impressões digitais são somadas às
        que já estão lá, lidas na hora."""
        estado_id = self._split_estado().id
        for tentativa in range(5):
            try:
                with self.env.registry.cursor() as cr:
                    estado = (
                        self.env(cr=cr)["split.bigquery.estado"]
                        .sudo()
                        .browse(estado_id)
                    )
                    dados = dict(vals)
                    if zerar:
                        dados["assinaturas"] = "{}"
                    elif publicadas:
                        try:
                            guardadas = json.loads(estado.assinaturas or "{}")
                        except ValueError:
                            guardadas = {}
                        guardadas.update(publicadas)
                        dados["assinaturas"] = json.dumps(guardadas)
                    estado.write(dados)
                break
            except psycopg2.errors.SerializationFailure:
                time.sleep(0.5 * (tentativa + 1))
        self.invalidate_recordset(
            ["ultima_publicacao", "ultimo_resultado", "assinaturas"]
        )
        self._split_estado().invalidate_recordset()

    # --- botão: testar -----------------------------------------------
    def action_testar(self):
        cliente = self._cliente()
        info = cliente.conjunto(self.conjunto_site.strip())
        local = info.get("location") or self.local
        if local != self.local:
            self.local = local
        try:
            cliente.conjunto(self.conjunto.strip())
            destino = f"O conjunto {self.conjunto} existe."
        except UserError:
            destino = (
                f"ATENÇÃO: o conjunto {self.conjunto} ainda não existe. "
                "Crie-o antes de publicar."
            )
        self._registrar(
            f"Conexão OK ({self.conta_servico}).\n"
            f"Local dos dados: {local}.\n{destino}"
        )

    # --- botão: importar o que o site usa hoje -----------------------
    def action_importar_origem(self):
        """Uma vez só: traz para o Odoo o conteúdo atual das tabelas do site,
        a partir das cópias origem_* criadas no conjunto do Odoo."""
        cliente = self._cliente()
        base = f"`{self.projeto}.{self.conjunto}"
        relatorio = []

        # Budgets: completa os campos das contas analíticas de mesmo nome.
        linhas = cliente.consultar(f"SELECT * FROM {base}.origem_t_budgets`")
        contas = self._budgets()
        por_nome = {c.name.strip().upper(): c for c in contas}
        faltando = []
        for r in linhas:
            conta = por_nome.get(_texto(r.get("budget")).upper())
            if not conta:
                if _texto(r.get("budget")):
                    faltando.append(_texto(r.get("budget")))
                continue
            conta.write(
                {
                    "split_natureza": _texto(r.get("natureza")),
                    "split_planilha": _texto(r.get("planilha")),
                    "split_situacao": _texto(r.get("situacao")),
                    "split_unid_negocio": _texto(r.get("unid_negocio")),
                    "split_budget_geral": _texto(r.get("budget_geral")),
                    "split_empresa": _texto(r.get("empresa")),
                    "split_projeto": _texto(r.get("projeto")),
                    "split_tipo": _texto(r.get("tipo")),
                    "split_emails_acesso": _texto(r.get("email_com_acesso")),
                }
            )
        relatorio.append(self._resumo("Budgets", len(linhas) - len(faltando), faltando))

        # Justificativas: completa budget geral e natureza pelo texto.
        linhas = cliente.consultar(f"SELECT * FROM {base}.origem_t_justificativas`")
        Just = self.env["split.justificativa"].sudo().with_context(active_test=False)
        por_nome = {j.name.strip().upper(): j for j in Just.search([])}
        faltando = []
        for r in linhas:
            just = por_nome.get(_texto(r.get("justificativa")).upper())
            if not just:
                if _texto(r.get("justificativa")):
                    faltando.append(_texto(r.get("justificativa")))
                continue
            just.write(
                {
                    "split_budget_geral": _texto(r.get("budget_geral")),
                    "split_natureza": _texto(r.get("natureza")),
                }
            )
        relatorio.append(
            self._resumo("Justificativas", len(linhas) - len(faltando), faltando)
        )

        # E-mails: acrescenta os que ainda não existem.
        Email = self.env["split.email.site"].sudo().with_context(active_test=False)
        existentes = set(Email.search([]).mapped("name"))
        novos = []
        for r in cliente.consultar(f"SELECT emails FROM {base}.origem_t_emails`"):
            email = _texto(r.get("emails")).lower()
            if email and email not in existentes:
                existentes.add(email)
                novos.append({"name": email})
        Email.create(novos)
        relatorio.append(f"E-mails: {len(novos)} incluídos.")

        # Rastreio e funções: só se ainda estiverem vazios no Odoo.
        Rastreio = self.env["split.rastreio"].sudo()
        if Rastreio.search_count([]):
            relatorio.append("Rastreio: já tinha dados no Odoo, nada importado.")
        else:
            linhas = cliente.consultar(f"SELECT * FROM {base}.origem_t_rastreio`")
            Rastreio.create(
                [
                    {
                        "departamento": _texto(r.get("departamento")),
                        "name": _texto(r.get("nome_completo")),
                        "cpf": _texto(r.get("cpf")),
                        "data_entrada": _data(r.get("data_entrada")),
                        "data_saida": _data(r.get("data_saida")),
                    }
                    for r in linhas
                    if _texto(r.get("nome_completo")) and _texto(r.get("departamento"))
                ]
            )
            relatorio.append(
                f"Rastreio: {Rastreio.search_count([])} períodos importados."
            )

        Funcao = (
            self.env["split.funcao.tributacao"].sudo().with_context(active_test=False)
        )
        if Funcao.search_count([]):
            relatorio.append(
                "Funções de tributação: já tinha dados no Odoo, nada importado."
            )
        else:
            linhas = cliente.consultar(
                f"SELECT * FROM {base}.origem_t_funcoes_tributacao`"
            )
            Funcao.create(
                [
                    {"name": _texto(r.get("funcao")), "codigo": _texto(r.get("codigo"))}
                    for r in linhas
                    if _texto(r.get("funcao"))
                ]
            )
            relatorio.append(
                f"Funções de tributação: {Funcao.search_count([])} importadas."
            )

        self._registrar("IMPORTAÇÃO\n" + "\n".join(relatorio))

    @staticmethod
    def _resumo(nome, achados, faltando):
        texto = f"{nome}: {achados} atualizados."
        if faltando:
            amostra = ", ".join(faltando[:30])
            resto = f" (e mais {len(faltando) - 30})" if len(faltando) > 30 else ""
            texto += f" Sem par no Odoo ({len(faltando)}): {amostra}{resto}."
        return texto

    # --- botão: publicar (tudo, sempre) --------------------------------
    def action_publicar(self):
        """Zera as impressões digitais: a tarefa automática republica tudo, em
        rodadas de até ~50 s, nos próximos minutos (sem prender a tela)."""
        self.ensure_one()
        self._split_estado_gravar(
            {
                "ultimo_resultado": "Pedido de publicar tudo de novo: a tarefa "
                "automática "
                "republica as tabelas nos próximos minutos."
            },
            zerar=True,
        )
        if self.publicar_automatico:
            self.env.ref("split_financeiro.cron_split_bigquery").sudo()._trigger()
            mensagem = (
                "Pedido feito. O Odoo republica todas as tabelas em segundo plano, nos "
                "próximos "
                'minutos. Acompanhe em "Resultado da última ação".'
            )
        else:
            mensagem = self._split_publicar()
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "BigQuery",
                "message": mensagem,
                "type": "success",
                "sticky": False,
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }

    def _split_publicar(self, nomes=None):
        """Publica as tabelas (todas, ou só as de `nomes`) e guarda a
        impressão digital de cada uma. Devolve o resumo em texto."""
        self.ensure_one()
        self.env.cr.execute("SELECT pg_try_advisory_xact_lock(%s)", [TRAVA_PUBLICACAO])
        if not self.env.cr.fetchone()[0]:
            return (
                "BigQuery: outra publicação em andamento; esta fica para o próximo "
                "minuto."
            )
        inicio = time.monotonic()
        # A impressão é tirada ANTES de montar as linhas: se algo mudar
        # no meio, a próxima checagem percebe e publica de novo.
        atuais = self._split_assinaturas_atuais()
        cliente = self._cliente()
        relatorio, erros, publicadas, adiadas = [], 0, {}, []
        for tabela, (esquema, linhas) in self._tabelas().items():
            if nomes is not None and tabela not in nomes:
                continue
            if time.monotonic() - inicio > LIMITE_SEGUNDOS:
                adiadas.append(tabela)
                continue
            try:
                cliente.substituir_tabela(
                    self.conjunto.strip(), tabela, esquema, linhas
                )
                relatorio.append(f"{tabela}: {len(linhas)} linhas.")
                publicadas[tabela] = atuais.get(tabela)
            except Exception as e:
                erros += 1
                _logger.exception("Split BigQuery: falha em %s", tabela)
                relatorio.append(f"{tabela}: ERRO — {e}")
        if adiadas:
            relatorio.append(
                f"Ficaram para o próximo minuto ({len(adiadas)}): {', '.join(adiadas)}."
            )
        texto = (
            f"PUBLICAÇÃO ({'com erros' if erros else 'ok'}) às "
            f"{self._hora_local(fields.Datetime.now()):%H:%M:%S}\n"
            + "\n".join(relatorio)
        )
        self._split_estado_gravar(
            {"ultima_publicacao": fields.Datetime.now(), "ultimo_resultado": texto},
            publicadas=publicadas,
        )
        return texto

    def _split_publicar_mudancas(self):
        """Checagem leve: publica só as tabelas que mudaram desde a última vez.
        Sem mudança, não grava nada (nem a data da publicação)."""
        self.ensure_one()
        if not self.chave_arquivo:
            return "BigQuery: sem chave, nada publicado."
        guardadas = self._split_assinaturas_guardadas()
        mudaram = [
            t
            for t, a in self._split_assinaturas_atuais().items()
            if guardadas.get(t) != a
        ]
        if not mudaram:
            return "BigQuery: nada mudou."
        return self._split_publicar(mudaram)

    def _split_fontes(self):
        """De onde sai cada tabela (modelo e filtro), para tirar a impressão digital."""
        plano = (
            self.env["account.analytic.plan"]
            .sudo()
            .search([("name", "=ilike", "Budgets")], limit=1)
        )
        if not plano:
            raise UserError(_('Não encontrei o plano analítico "Budgets".'))
        sem_filtro_ativo = {"active_test": False}
        return {
            "t_budgets": (
                self.env["account.analytic.account"]
                .sudo()
                .with_context(**sem_filtro_ativo),
                [("plan_id", "child_of", plano.id)],
            ),
            "t_justificativas": (self.env["split.justificativa"].sudo(), []),
            "t_cadastros": (
                self.env["res.partner"].sudo().with_context(**sem_filtro_ativo),
                [("split_cadastro_financeiro", "=", True)],
            ),
            "t_emails": (self.env["split.email.site"].sudo(), []),
            "t_rastreio": (self.env["split.rastreio"].sudo(), []),
            "t_funcoes_tributacao": (self.env["split.funcao.tributacao"].sudo(), []),
            "t_paineis": (
                self.env["split.painel"].sudo().with_context(active_test=False),
                [],
            ),
            "t_acesso_paineis": (self.env["split.painel.acesso"].sudo(), []),
            # O PAGO muda quando uma linha muda, quando algo é conciliado ou
            # desconciliado, ou quando muda um cadastro, serviço ou justificativa.
            "t_pagos": [
                (self.env["account.move.line"].sudo(), []),
                (self.env["account.partial.reconcile"].sudo(), []),
                (self.env["account.bank.statement.line"].sudo(), []),
                (self.env["account.analytic.line"].sudo(), []),
                # Budget renomeado: o nome muda nas linhas do PAGO.
                (
                    self.env["account.analytic.account"]
                    .sudo()
                    .with_context(active_test=False),
                    [],
                ),
            ],
            # Saldo das contas no site: extratos dos diários e câmbio.
            "t_movimentos_bancos": [
                (self.env["account.bank.statement.line"].sudo(), []),
                (
                    self.env["account.journal"].sudo().with_context(active_test=False),
                    [],
                ),
            ],
            "t_cambio": (self.env["split.cambio.bacen"].sudo(), []),
            # Extrato em reais da SplitUS/SplitCA: muda com o extrato e com a PTAX.
            "t_extrato_reais": [
                (self.env["account.bank.statement.line"].sudo(), []),
                (
                    self.env["account.journal"].sudo().with_context(active_test=False),
                    [],
                ),
                (self.env["split.cambio.bacen"].sudo(), []),
            ],
        }

    def _split_assinaturas_atuais(self):
        """Quantidade + soma dos ids + última alteração, numa consulta só por tabela.
        Muda quando algo é criado, alterado, arquivado ou apagado."""
        resultado = {}
        for tabela, fontes in self._split_fontes().items():
            partes = []
            for Modelo, dominio in fontes if isinstance(fontes, list) else [fontes]:
                linhas = Modelo._read_group(
                    dominio, [], ["__count", "id:sum", "write_date:max"]
                )
                quantidade, soma, ultima = linhas[0] if linhas else (0, 0, False)
                partes.append(f"{quantidade}|{soma or 0}|{ultima or ''}")
            resultado[tabela] = "/".join(partes)
        # Os parâmetros mudam só quando o campo muda (não a cada sincronização).
        resultado["t_parametros"] = (
            f"pago_odoo_desde={self.pago_odoo_desde or ''};"
            f"categorias_odoo_desde={self.categorias_odoo_desde or ''}"
        )
        # Versão do módulo: depois de uma atualização (coluna nova, por exemplo),
        # todas as tabelas são publicadas de novo.
        versao = (
            self.env["ir.module.module"]
            .sudo()
            .search([("name", "=", "split_financeiro")], limit=1)
            .latest_version
            or ""
        )
        return {
            tabela: f"{assinatura}#v{versao}"
            for tabela, assinatura in resultado.items()
        }

    # --- despesas do site ---------------------------------------------
    def _cliente_supabase(self):
        self.ensure_one()
        if not (self.supabase_url and self.supabase_chave):
            raise UserError(_("Preencha o endereço e a chave do Supabase."))
        from .despesa_site import SupabaseCliente

        # Aceita o endereço com ou sem o final /rest/v1.
        url = self.supabase_url.strip().rstrip("/")
        if url.endswith("/rest/v1"):
            url = url[: -len("/rest/v1")]
        return SupabaseCliente(url, self.supabase_chave.strip())

    def action_sincronizar_site(self, varrer=True):
        self.ensure_one()
        agora = fields.Datetime.now()
        Caixa = self.env["split.despesa.site"].sudo()
        antes = Caixa.search_count([])
        # Passada leve: manda ao site só o que mudou desde a última (com
        # 2 minutos de folga). A varredura completa (a cada 10 minutos, ou
        # no botão) confere tudo.
        desde = None
        if not varrer and self.site_ultimo_envio:
            desde = self.site_ultimo_envio - timedelta(minutes=2)
        cursor = Caixa._split_sincronizar(
            self._cliente_supabase(), self.site_cursor or "", varrer, desde_envio=desde
        )
        vals = {
            "site_cursor": cursor,
            "site_ultima_sincronizacao": agora,
            "site_ultimo_envio": agora,
            "site_resultado": f"OK às {self._hora_local(agora):%H:%M:%S}. "
            f"Despesas na caixa: {Caixa.search_count([])} "
            f"(antes: {antes}).",
        }
        if varrer:
            vals["site_ultima_varredura"] = agora
        self.sudo().write(vals)

    def _hora_local(self, momento):
        """O cron roda sem fuso; o horário mostrado é o de Brasília."""
        fuso = pytz.timezone(self.env.user.tz or "America/Sao_Paulo")
        return pytz.utc.localize(momento).astimezone(fuso)

    def action_reiniciar_leitura_site(self):
        """Lê tudo de novo na próxima sincronização."""
        self.sudo().write({"site_cursor": False})

    @api.model
    def _cron_sincronizar_site(self):
        config = self._principal()
        if not config.sincronizar_site:
            return
        ultima = config.site_ultima_varredura
        varrer = not ultima or (fields.Datetime.now() - ultima).total_seconds() > 600
        try:
            config.action_sincronizar_site(varrer=varrer)
        except Exception as e:
            _logger.exception("Split: sincronização do site falhou")
            self.env.cr.rollback()
            config.sudo().write({"site_resultado": f"FALHOU: {e}"})
        try:
            config._split_atender_pedidos()
        except Exception:
            _logger.exception(
                "Split: falha ao atender os pedidos de atualização do site"
            )

    @api.model
    def _cron_publicar(self):
        config = self._principal()
        if not (config.publicar_automatico and config.chave_arquivo):
            return
        try:
            config._split_publicar_mudancas()
        except Exception as e:
            _logger.exception("Split BigQuery: publicação automática falhou")
            config._registrar(f"PUBLICAÇÃO AUTOMÁTICA FALHOU\n{e}")

    # --- botão "Atualizar agora" (site e Odoo) --------------------------
    def _split_atender_pedidos(self):
        """Atende os pedidos do botão "Atualizar agora" do site: manda ao site
        tudo dos budgets pedidos (não só o que mudou), publica no BigQuery o
        que mudou e marca o pedido como feito. O site então recarrega sozinho."""
        self.ensure_one()
        if not (self.supabase_url and self.supabase_chave):
            return
        cliente = self._cliente_supabase()
        try:
            pedidos = cliente.ler(
                TABELA_PEDIDOS,
                "id,budgets,todos",
                {"situacao": "eq.pendente", "order": "id"},
            )
        except UserError as e:
            # Tabela ainda não criada no Supabase: não é erro do Odoo.
            _logger.warning("Split: não li os pedidos de atualização: %s", e)
            return
        if not pedidos:
            return
        todos = any(p.get("todos") for p in pedidos)
        budgets = {
            str(b).strip().upper() for p in pedidos for b in (p.get("budgets") or [])
        }
        try:
            with self.env.cr.savepoint():
                self.env["split.despesa.site"].sudo()._split_enviar_ao_site(
                    cliente, budgets=None if todos else budgets
                )
                partes = ["Site: controles atualizados."]
                if self.chave_arquivo:
                    partes.append(self._split_publicar_mudancas().split("\n")[0])
            situacao, resultado = "feito", " ".join(partes)
        except Exception as e:
            _logger.exception("Split: pedido de atualização do site falhou")
            situacao, resultado = "erro", str(e)[:500]
        ids = ",".join(str(p["id"]) for p in pedidos)
        cliente.alterar(
            TABELA_PEDIDOS,
            {"id": f"in.({ids})"},
            {
                "situacao": situacao,
                "resultado": resultado,
                "atendido_em": fields.Datetime.now().isoformat() + "+00:00",
            },
        )

    # =================================================================
    # v_extrato_completo (view no BigQuery): Bling antes do corte, Odoo depois
    # =================================================================
    def _split_colunas(self, cliente, conjunto, tabela):
        linhas = cliente.consultar(
            f"SELECT column_name, data_type FROM "
            f"`{self.projeto}.{conjunto}.INFORMATION_SCHEMA.COLUMNS` "
            f"WHERE table_name = '{tabela}'"
        )
        return {
            lin["column_name"].lower(): (
                lin["column_name"],
                (lin["data_type"] or "").upper(),
            )
            for lin in linhas
        }

    @staticmethod
    def _split_expr(colunas, nomes, tipo):
        """Expressão SQL da primeira coluna que existir,
        convertida para o tipo pedido.
        """
        for nome in nomes:
            if nome in colunas:
                real, tipo_bq = colunas[nome]
                c = f"`{real}`"
                if tipo == "DATE":
                    if tipo_bq == "DATE":
                        return c
                    if tipo_bq in ("TIMESTAMP", "DATETIME"):
                        return f"DATE({c})"
                    return (
                        f"COALESCE(SAFE.PARSE_DATE('%Y-%m-%d', SUBSTR(CAST({c} AS "
                        f"STRING), 1, 10)), "
                        f"SAFE.PARSE_DATE('%d/%m/%Y', SUBSTR(CAST({c} AS STRING), 1, "
                        f"10)))"
                    )
                if tipo == "FLOAT64":
                    if tipo_bq in (
                        "INT64",
                        "FLOAT64",
                        "NUMERIC",
                        "BIGNUMERIC",
                        "INTEGER",
                        "FLOAT",
                    ):
                        return f"CAST({c} AS FLOAT64)"
                    t = f"TRIM(CAST({c} AS STRING))"
                    return (
                        f"SAFE_CAST(CASE WHEN STRPOS({t}, ',') > 0 AND STRPOS({t}, "
                        f"'.') > 0 "
                        f"THEN REPLACE(REPLACE({t}, '.', ''), ',', '.') "
                        f"WHEN STRPOS({t}, ',') > 0 THEN REPLACE({t}, ',', '.') ELSE "
                        f"{t} END AS FLOAT64)"
                    )
                return f"CAST({c} AS STRING)"
        return f"CAST(NULL AS {tipo})"

    def _split_sql_extrato(self, col_saidas, col_entradas):
        raw, odoo, proj = (
            self.conjunto_site.strip(),
            self.conjunto.strip(),
            self.projeto,
        )
        e = self._split_expr
        parametro = (
            f"(SELECT COALESCE(MAX(SAFE.PARSE_DATE('%Y-%m-%d', valor)), DATE "
            f"'2027-01-01') "
            f"FROM `{proj}.{odoo}.t_parametros` WHERE chave = '{{}}')"
        )
        corte = parametro.format("pago_odoo_desde")
        corte_cat = parametro.format("categorias_odoo_desde")

        def bling(colunas, tabela, tipo, sinal, nome_cols):
            data = e(colunas, ["data_liquidacao", "data_pagamento", "data"], "DATE")
            historico = e(colunas, ["historico"], "STRING")
            return f"""
    SELECT 'Bling' AS origem, '{tipo}' AS tipo, {data} AS data,
           {e(colunas, ["empresa"], "STRING")} AS empresa,
           {e(colunas, ["budget"], "STRING")} AS budget,
           {e(colunas, nome_cols, "STRING")} AS nome,
           {e(colunas, ["cpf_cnpj"], "STRING")} AS cpf_cnpj,
           {e(colunas, ["categoria"], "STRING")} AS categoria,
           REGEXP_EXTRACT({historico}, r'Justificativa#([^#]*)#') AS justificativa,
           CAST(NULL AS STRING) AS contrato, CAST(NULL AS STRING) AS servicos,
           {historico} AS historico,
           {e(colunas, ["conta_financeira", "conta"], "STRING")} AS conta,
           {sinal} * {e(colunas, ["valor_pago", "valor"], "FLOAT64")} AS valor
      FROM `{proj}.{raw}.{tabela}`
     WHERE {data} IS NOT NULL AND {data} < {corte}"""

        partes = []
        if col_saidas:
            partes.append(
                bling(col_saidas, "t_saidas", "Saída", -1, ["fornecedor", "nome"])
            )
        if col_entradas:
            partes.append(
                bling(
                    col_entradas,
                    "t_entradas",
                    "Entrada",
                    1,
                    ["cliente", "fornecedor", "nome"],
                )
            )
        partes.append(f"""
    SELECT 'Odoo' AS origem, 'Saída' AS tipo, data_pagamento AS data, empresa, budget,
    nome, cpf_cnpj,
           IF(data_pagamento >= {corte_cat}, categoria, NULL) AS categoria,
           justificativa, contrato, servicos, descricao AS historico, banco AS conta, -1
           * valor_brl AS valor
      FROM `{proj}.{odoo}.t_pagos`
     WHERE data_pagamento >= {corte}""")
        corpo = "\n    UNION ALL".join(partes)
        return f"""CREATE OR REPLACE VIEW `{proj}.{odoo}.v_extrato_completo` AS
SELECT origem, tipo, data, FORMAT_DATE('%Y-%m', data) AS mes, empresa, budget, nome,
cpf_cnpj, categoria,
       justificativa, contrato, servicos, historico, conta, ABS(valor) AS valor, valor
       AS valor_com_sinal
  FROM ({corpo}
  )"""

    def action_criar_extrato(self):
        """Cria (ou atualiza) a view v_extrato_completo no conjunto do Odoo."""
        self.ensure_one()
        cliente = self._cliente()
        raw = self.conjunto_site.strip()
        col_saidas = self._split_colunas(cliente, raw, "t_saidas")
        col_entradas = self._split_colunas(cliente, raw, "t_entradas")
        if not col_saidas:
            raise UserError(f"Não achei a t_saidas em {raw}.")
        # a t_parametros precisa existir (publica se ainda não foi)
        self._split_publicar(["t_parametros", "t_pagos"])
        cliente.consultar(self._split_sql_extrato(col_saidas, col_entradas))
        texto = (
            f"v_extrato_completo criada em {self.conjunto.strip()}: Bling (t_saidas"
            f"{' e t_entradas' if col_entradas else ''}) antes de "
            f"{self.pago_odoo_desde:%d/%m/%Y} "
            f"e Odoo (t_pagos) a partir dessa data."
        )
        self._registrar(texto)
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "BigQuery",
                "message": texto,
                "type": "success",
                "sticky": False,
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }

    def action_atualizar_agora(self):
        """Financeiro: puxa do site, manda tudo de volta, atende os pedidos na
        fila e publica no BigQuery o que mudou. Na hora."""
        self.ensure_one()
        partes = []
        if self.supabase_url and self.supabase_chave:
            self.action_sincronizar_site(varrer=True)
            partes.append(self.site_resultado or "Site sincronizado.")
            self._split_atender_pedidos()
        if self.chave_arquivo:
            partes.append(self._split_publicar_mudancas().split("\n")[0])
        if not partes:
            raise UserError(
                _(
                    "Configure o Supabase e a chave do BigQuery na Integração com o "
                    "site."
                )
            )
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "Atualizado",
                "message": " ".join(partes),
                "type": "success",
                "sticky": False,
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }

    # =================================================================
    # O que vai para cada tabela (mesmos nomes de coluna que o site lê)
    # =================================================================
    def _budgets(self):
        plano = (
            self.env["account.analytic.plan"]
            .sudo()
            .search([("name", "=ilike", "Budgets")], limit=1)
        )
        if not plano:
            raise UserError(_('Não encontrei o plano analítico "Budgets".'))
        return (
            self.env["account.analytic.account"]
            .sudo()
            .with_context(active_test=False)
            .search([("plan_id", "child_of", plano.id)], order="name")
        )

    def _tabelas(self):
        def texto(nome):
            return {"name": nome, "type": "STRING"}

        tabelas = {}

        # t_budgets
        colunas = [
            "natureza",
            "budget",
            "planilha",
            "situacao",
            "unid_negocio",
            "budget_geral",
            "empresa",
            "projeto",
            "tipo",
            "email_com_acesso",
            "cliente",
        ]
        # Colunas novas (Projetos e Departamentos), sempre no fim: o site lê as de cima.
        novas_texto = [
            "ano",
            "cliente_aprova",
            "cliente_paga",
            "sigla",
            "objeto",
            "numero_objeto",
            "chances",
            "moeda",
            "perfil",
            "departamento",
            "responsavel",
        ]
        novas_numero = [
            "na_projecao",
            "valor_moeda",
            "valor_reais",
            "cambio_ptax",
            "mc_pct",
            "mp_pct",
            "cp_pct",
            "valor_budget",
            "orcamento_ano",
        ]
        novas_data = ["data_inicio", "data_fim"]

        def numero(nome):
            return {"name": nome, "type": "FLOAT64"}

        def data_bq(nome):
            return {"name": nome, "type": "DATE"}

        def extras(c):
            projeto = c.split_natureza == "PROJETO"
            return {
                "ano": c.split_ano or "",
                "cliente_aprova": c.split_cliente_aprova or "",
                "cliente_paga": c.split_cliente_paga or "",
                "sigla": c.split_sigla or "",
                "objeto": c.split_objeto_id.name or "",
                "numero_objeto": c.split_numero_objeto or "",
                "chances": c.split_chances or "",
                "moeda": c.split_moeda or "",
                "perfil": c.split_perfil_id.name or "",
                "departamento": c.split_depto_id.name or "",
                "responsavel": c.split_responsavel_id.name or "",
                "na_projecao": 1.0 if c.split_na_projecao else 0.0,
                "valor_moeda": c.split_valor_moeda or 0.0,
                "valor_reais": c.split_valor_reais or 0.0,
                "cambio_ptax": c.split_cambio_taxa or 0.0,
                "mc_pct": c.split_mc_pct if projeto else 0.0,
                "mp_pct": c.split_mp_pct if projeto else 0.0,
                "cp_pct": c.split_cp_pct if projeto else 0.0,
                "valor_budget": c.split_cp_valor if projeto else 0.0,
                "orcamento_ano": c.split_orcamento_total or 0.0,
                # Departamento: o ano inteiro (01/01 a 31/12). Projeto: as datas do
                # projeto.
                "data_inicio": (
                    f"{c.split_ano}-01-01"
                    if c.split_natureza == "DEPARTAMENTO" and c.split_ano
                    else fields.Date.to_string(c.split_data_inicio)
                    if c.split_data_inicio
                    else None
                ),
                "data_fim": (
                    f"{c.split_ano}-12-31"
                    if c.split_natureza == "DEPARTAMENTO" and c.split_ano
                    else fields.Date.to_string(c.split_data_fim)
                    if c.split_data_fim
                    else None
                ),
            }

        tabelas["t_budgets"] = (
            [texto(c) for c in colunas]
            + [texto(c) for c in novas_texto]
            + [numero(c) for c in novas_numero]
            + [data_bq(c) for c in novas_data],
            [
                dict(
                    {
                        "natureza": c.split_natureza or "",
                        "budget": c.name,
                        "planilha": c.split_planilha or "",
                        "situacao": c.split_situacao or "",
                        "unid_negocio": c.split_unid_negocio or "",
                        "budget_geral": c.split_budget_geral or "",
                        "empresa": c.split_empresa or "",
                        "projeto": c.split_projeto or "",
                        "tipo": c.split_tipo or "",
                        "email_com_acesso": c.split_emails_acesso or "",
                        "cliente": c.partner_id.name or "",
                    },
                    **extras(c),
                )
                for c in self._budgets()
                if not c.split_fora_site
            ],
        )

        # t_justificativas (só as ativas aparecem para escolha no site)
        tabelas["t_justificativas"] = (
            [texto(c) for c in ("id", "justificativa", "budget_geral", "natureza")],
            [
                {
                    "id": str(j.id),
                    "justificativa": j.name,
                    "budget_geral": j.split_budget_geral or "",
                    "natureza": j.split_natureza or "",
                }
                for j in self.env["split.justificativa"].sudo().search([])
            ],
        )

        # t_cadastros (todos os cadastros financeiros, inclusive arquivados)
        parceiros = (
            self.env["res.partner"]
            .sudo()
            .with_context(active_test=False)
            .search([("split_cadastro_financeiro", "=", True)], order="name")
        )
        esquema = (
            [{"name": "id", "type": "INT64"}]
            + [
                texto(c)
                for c in (
                    "nome_completo",
                    "razao_social",
                    "cpf_cnpj",
                    "tipo_pessoa",
                    "tipo_contato",
                    "cpf_vinculado",
                    "cpf_convenia",
                    "nome_creditos",
                    "nome_social",
                    "email_pessoal",
                    "email_profissional",
                    "porte",
                    "regime_tributario",
                    "situacao_receita",
                    "data_situacao_receita",
                )
            ]
            + [{"name": "mei", "type": "BOOL"}, {"name": "ativo", "type": "BOOL"}]
        )
        tabelas["t_cadastros"] = (
            esquema,
            [
                {
                    "id": p.id,
                    "nome_completo": p.name or "",
                    "razao_social": p.split_razao_social or "",
                    "cpf_cnpj": p.split_cpf_cnpj or "",
                    "tipo_pessoa": TIPO_PESSOA.get(p.split_tipo_pessoa, ""),
                    "tipo_contato": TIPO_CONTATO.get(p.split_tipo_contato, ""),
                    "cpf_vinculado": p.split_cpf_vinculado or "",
                    # Mesmo valor com o nome antigo: o site ainda lê cpf_convenia.
                    "cpf_convenia": p.split_cpf_vinculado or "",
                    "nome_creditos": p.split_nome_creditos or "",
                    "nome_social": p.split_nome_social or "",
                    "email_pessoal": p.split_email_pessoal or "",
                    "email_profissional": p.split_email_profissional or "",
                    "porte": p.split_receita_porte or "",
                    "regime_tributario": p.split_receita_regime or "",
                    "situacao_receita": p.split_receita_situacao_cadastral or "",
                    "data_situacao_receita": (
                        p.split_receita_data_situacao.isoformat()
                        if p.split_receita_data_situacao
                        else ""
                    ),
                    "mei": p.split_receita_simei == "sim",
                    "ativo": bool(p.active),
                }
                for p in parceiros
            ],
        )

        # t_emails
        tabelas["t_emails"] = (
            [texto("emails")],
            [
                {"emails": e.name}
                for e in self.env["split.email.site"].sudo().search([])
            ],
        )

        # t_rastreio
        tabelas["t_rastreio"] = (
            [
                texto(c)
                for c in (
                    "departamento",
                    "nome_completo",
                    "cpf",
                    "data_entrada",
                    "data_saida",
                    "id",
                )
            ],
            [
                {
                    "departamento": r.departamento,
                    "nome_completo": r.name,
                    "cpf": r.cpf or "",
                    "data_entrada": r.data_entrada.isoformat()
                    if r.data_entrada
                    else "",
                    "data_saida": r.data_saida.isoformat() if r.data_saida else "",
                    # A coluna id do site é o id do CADASTRO financeiro. A linha
                    # manual não tem cadastro (o site acha a pessoa pelo CPF); o id
                    # da própria linha podia coincidir com o cadastro de outra pessoa.
                    "id": "",
                }
                for r in self.env["split.rastreio"].sudo().search([])
            ],
        )

        # t_funcoes_tributacao
        tabelas["t_funcoes_tributacao"] = (
            [texto(c) for c in ("id", "funcao", "codigo", "funcao_en")],
            [
                {
                    "id": str(f.id),
                    "funcao": f.name,
                    "codigo": f.codigo or "",
                    "funcao_en": (f.name_en or "").strip(),
                }
                for f in self.env["split.funcao.tributacao"].sudo().search([])
            ],
        )

        # t_paineis: painéis da tela Painéis do site (só os ativos, na ordem)
        from .paineis import palavras_do_texto

        tabelas["t_paineis"] = (
            [
                texto("id"),
                texto("nome"),
                texto("palavras"),
                {"name": "ordem", "type": "INT64"},
                texto("cor"),
                texto("tipo_busca"),
            ],
            [
                {
                    "id": str(p.id),
                    "nome": p.name,
                    "palavras": ",".join(palavras_do_texto(p.palavras)),
                    "ordem": i,
                    "cor": p.cor or "#8B95FF",
                    "tipo_busca": p.tipo_busca or "justificativa",
                }
                for i, p in enumerate(self.env["split.painel"].sudo().search([]))
            ],
        )

        # t_acesso_paineis: quem vê os painéis (entra no site mesmo sem controle)
        tabelas["t_acesso_paineis"] = (
            [
                texto("email"),
                {"name": "paineis", "type": "BOOL"},
                {"name": "chat", "type": "BOOL"},
            ],
            [
                {"email": a.email, "paineis": bool(a.paineis), "chat": bool(a.chat)}
                for a in self.env["split.painel.acesso"].sudo().search([])
            ],
        )

        # t_pagos: o que já foi pago, por budget e por pagamento
        tabelas["t_pagos"] = self._split_tabela_pagos()

        # t_movimentos_bancos e t_cambio: saldo das contas na tela Painéis do site
        tabelas["t_movimentos_bancos"] = self._split_tabela_movimentos()
        tabelas["t_cambio"] = self._split_tabela_cambio()
        tabelas["t_extrato_reais"] = self._split_tabela_extrato_reais()

        # t_parametros: combinados entre Odoo e site
        tabelas["t_parametros"] = (
            [texto("chave"), texto("valor")],
            [
                {
                    "chave": "pago_odoo_desde",
                    "valor": self.pago_odoo_desde.isoformat()
                    if self.pago_odoo_desde
                    else "",
                },
                {
                    "chave": "categorias_odoo_desde",
                    "valor": self.categorias_odoo_desde.isoformat()
                    if self.categorias_odoo_desde
                    else "",
                },
            ],
        )

        return tabelas

    def _split_coluna_budget(self):
        """Coluna da linha analítica onde fica o budget.

        Só o plano principal do Odoo usa account_id; os outros planos têm
        coluna própria (x_planN_id). Pergunta ao Odoo em vez de supor."""
        coluna = self.env["account.analytic.line"]._split_coluna_budget()
        if not coluna:
            raise UserError(_('Não encontrei a coluna do plano analítico "Budgets".'))
        return coluna

    def _split_tabela_movimentos(self):
        """Extrato de cada diário (banco, caixa, cartão), somado por dia, na
        moeda do diário. O site soma isso ao saldo de 31/12/2022 e ao que veio
        do Bling antes do corte para chegar ao saldo de cada conta."""

        def texto(nome):
            return {"name": nome, "type": "STRING"}

        esquema = [
            texto("diario"),
            texto("empresa"),
            texto("moeda"),
            {"name": "data", "type": "DATE"},
            {"name": "entradas", "type": "FLOAT64"},
            {"name": "saidas", "type": "FLOAT64"},
            {"name": "linhas", "type": "INT64"},
        ]
        Linha = (
            self.env["account.bank.statement.line"]
            .sudo()
            .with_context(active_test=False)
        )
        somas = {}
        for campo, sinal in (("entradas", ">"), ("saidas", "<")):
            for diario, dia, total, quantidade in Linha._read_group(
                [("move_id.state", "=", "posted"), ("amount", sinal, 0)],
                ["journal_id", "date:day"],
                ["amount:sum", "__count"],
            ):
                if not diario or not dia:
                    continue
                chave = (diario.id, dia)
                if chave not in somas:
                    somas[chave] = {
                        "diario": diario.name or "",
                        "empresa": diario.company_id.name or "",
                        "moeda": (
                            diario.currency_id or diario.company_id.currency_id
                        ).name
                        or "",
                        "data": dia.isoformat(),
                        "entradas": 0.0,
                        "saidas": 0.0,
                        "linhas": 0,
                    }
                somas[chave][campo] = round(abs(total or 0.0), 2)
                somas[chave]["linhas"] += quantidade
        return esquema, list(somas.values())

    def _split_tabela_extrato_reais(self):
        """Extrato em reais das contas da SplitUS/SplitCA, somado por dia (sem
        descrição, pelo mesmo cuidado da t_movimentos_bancos). Cada dia traz o
        saldo na moeda e em reais; o último dia do mês traz a diferença cambial."""

        def texto(nome):
            return {"name": nome, "type": "STRING"}

        def numero(nome):
            return {"name": nome, "type": "FLOAT64"}

        esquema = [
            texto("diario"),
            texto("empresa"),
            texto("moeda"),
            {"name": "data", "type": "DATE"},
            numero("entradas_moeda"),
            numero("saidas_moeda"),
            numero("ptax"),
            numero("entradas_reais"),
            numero("saidas_reais"),
            numero("diferenca_cambial"),
            numero("saldo_moeda"),
            numero("saldo_reais"),
            {"name": "linhas", "type": "INT64"},
        ]
        linhas = []
        Diario = self.env["account.journal"].sudo()
        for diario in Diario.search([("type", "=", "bank")]):
            if not diario._split_tem_extrato_reais():
                continue
            try:
                extrato = diario._split_extrato_reais()
            except UserError:
                continue  # antes de 01/01/2027 ou sem PTAX: nada a publicar
            dias = {}
            for lin in extrato:
                if lin["tipo"] == "saldo_inicial":
                    continue
                dia = dias.setdefault(
                    lin["data"],
                    {
                        "diario": diario.name or "",
                        "empresa": diario.company_id.name or "",
                        "moeda": diario._split_moeda_extrato(),
                        "data": lin["data"].isoformat(),
                        "entradas_moeda": 0.0,
                        "saidas_moeda": 0.0,
                        "ptax": lin["ptax"],
                        "entradas_reais": 0.0,
                        "saidas_reais": 0.0,
                        "diferenca_cambial": 0.0,
                        "saldo_moeda": 0.0,
                        "saldo_reais": 0.0,
                        "linhas": 0,
                    },
                )
                if lin["tipo"] == "diferenca":
                    dia["diferenca_cambial"] = lin["valor_reais"]
                    dia["ptax"] = lin["ptax"]
                elif lin["valor_moeda"] >= 0:
                    dia["entradas_moeda"] = round(
                        dia["entradas_moeda"] + lin["valor_moeda"], 2
                    )
                    dia["entradas_reais"] = round(
                        dia["entradas_reais"] + lin["valor_reais"], 2
                    )
                    dia["linhas"] += 1
                else:
                    dia["saidas_moeda"] = round(
                        dia["saidas_moeda"] - lin["valor_moeda"], 2
                    )
                    dia["saidas_reais"] = round(
                        dia["saidas_reais"] - lin["valor_reais"], 2
                    )
                    dia["linhas"] += 1
                dia["saldo_moeda"] = lin["saldo_moeda"]
                dia["saldo_reais"] = lin["saldo_reais"]
            linhas.extend(dias.values())
        return esquema, linhas

    def _split_tabela_cambio(self):
        """Quanto vale 1 USD, CAD e EUR em reais (PTAX venda): hoje e no último
        dia de cada um dos 13 meses anteriores (para o saldo mês a mês)."""
        esquema = [
            {"name": "moeda", "type": "STRING"},
            {"name": "data", "type": "DATE"},
            {"name": "taxa_brl", "type": "FLOAT64"},
        ]
        Ptax = self.env["split.cambio.bacen"].sudo()
        hoje = fields.Date.context_today(self)
        datas, dia = [hoje], hoje.replace(day=1)
        for _volta in range(13):
            dia = dia - timedelta(days=1)
            datas.append(dia)
            dia = dia.replace(day=1)
        linhas = []
        for moeda in ("USD", "CAD", "EUR"):
            for data in datas:
                taxa = Ptax.taxa(moeda, data)
                if taxa:
                    linhas.append(
                        {"moeda": moeda, "data": data.isoformat(), "taxa_brl": taxa}
                    )
        return esquema, linhas

    def _split_tabela_pagos(self):
        """Uma linha por (linha da conta x budget x pagamento), só saídas pagas.

        - Data e mês: os da linha do extrato (ou do pagamento lançado à mão).
        - Pagamento parcial: entra a parte proporcional de cada pagamento.
        - Valor em reais pelo câmbio da própria linha; sem câmbio, pelo da
          linha do extrato que pagou.
        - Conta que veio do site: leva a despesa (linha + mês) de origem.
        """

        def texto(nome):
            return {"name": nome, "type": "STRING"}

        esquema = [
            texto("id"),
            texto("budget"),
            texto("empresa"),
            {"name": "data_pagamento", "type": "DATE"},
            texto("mes"),
            {"name": "valor_brl", "type": "FLOAT64"},
            {"name": "valor_empresa", "type": "FLOAT64"},
            texto("moeda_empresa"),
            {"name": "sem_cambio", "type": "BOOL"},
            texto("cadastro_id"),
            texto("nome"),
            texto("cpf_cnpj"),
            texto("contrato"),
            texto("servicos"),
            texto("ids_servicos"),
            texto("justificativa"),
            texto("id_justificativa"),
            texto("categoria"),
            texto("descricao"),
            texto("conta"),
            texto("banco"),
            texto("linha_extrato"),
            texto("rotulo"),
            texto("origem"),
            texto("id_despesa"),
            texto("id_linha"),
            texto("mes_site"),
        ]

        # Budgets técnicos (ex.: IGNORAR, das transferências entre contas)
        # aparecem no Saídas e entradas, mas não são pagamento.
        budgets = self._budgets().filtered(lambda b: not b.split_fora_site)
        Linha = self.env["account.analytic.line"].sudo()
        coluna = self._split_coluna_budget()
        linhas = Linha.search(
            [
                ("split_pag_data", "!=", False),
                ("amount", "<", 0),
                (coluna, "in", budgets.ids),
            ],
            order="id",
        )
        rotulos = dict(
            self.env["account.move.line"]._fields["split_contrato"].selection
        )
        dados = []
        for al in linhas:
            movimento = al.move_line_id
            move = movimento.move_id
            parceiro = al.partner_id or movimento.partner_id or move.partner_id
            despesa = movimento.split_despesa_site_id
            moeda_empresa = al.company_id.currency_id.name or ""
            base = {
                "budget": al[coluna].name or "",
                "empresa": al.company_id.name or "",
                "moeda_empresa": moeda_empresa,
                "cadastro_id": str(parceiro.id) if parceiro else "",
                "nome": (parceiro.name or "") if parceiro else "",
                "cpf_cnpj": (parceiro.split_cpf_cnpj or "") if parceiro else "",
                "contrato": rotulos.get(movimento.split_contrato, "")
                if movimento.split_contrato
                else "",
                "servicos": " | ".join(movimento.split_servico_ids.mapped("name")),
                "ids_servicos": " | ".join(
                    str(i) for i in movimento.split_servico_ids.ids
                ),
                "justificativa": movimento.split_justificativa_id.name or "",
                "id_justificativa": str(movimento.split_justificativa_id.id or ""),
                "categoria": al.general_account_id.display_name or "",
                "descricao": movimento.name or "",
                "conta": move.name or "",
                "origem": "site" if move.split_origem == "site" else "odoo",
                "id_despesa": (despesa.id_despesa or "") if despesa else "",
                "id_linha": (despesa.id_linha or "") if despesa else "",
                "mes_site": (despesa.mes or "") if despesa else "",
            }
            valor_linha = abs(al.amount or 0.0)
            brl_linha = abs(al.split_pago_brl or 0.0)
            for (
                extrato,
                banco,
                data_pg,
                fracao,
                pagamento,
            ) in al._split_pagamentos_detalhados():
                valor_empresa = valor_linha * fracao
                sem_cambio = False
                if moeda_empresa == "BRL":
                    brl = valor_empresa
                elif brl_linha:
                    brl = brl_linha * fracao
                elif (
                    extrato and extrato.split_valor_brl and extrato.split_valor_empresa
                ):
                    brl = valor_empresa * abs(
                        extrato.split_valor_brl / extrato.split_valor_empresa
                    )
                else:
                    brl, sem_cambio = 0.0, True
                dados.append(
                    {
                        **base,
                        "id": f"{al.id}-{pagamento.id}",
                        "data_pagamento": data_pg.isoformat() if data_pg else None,
                        "mes": f"{MESES_SITE[data_pg.month - 1]}.{data_pg.year}"
                        if data_pg
                        else "",
                        "valor_brl": round(brl, 2),
                        "valor_empresa": round(valor_empresa, 2),
                        "sem_cambio": sem_cambio,
                        "banco": banco.name or "",
                        "linha_extrato": (extrato.split_seq_mes or "")
                        if extrato
                        else "",
                        "rotulo": (extrato.payment_ref or "") if extrato else "",
                    }
                )
        return esquema, dados


class SplitBigQueryEstado(models.Model):
    """Resultado das publicações no BigQuery (um registro só), separado da
    configuração para não disputar gravação com a sincronização do site."""

    _name = "split.bigquery.estado"
    _description = "Estado das publicações no BigQuery"

    ultima_publicacao = fields.Datetime("Última publicação", readonly=True)
    ultimo_resultado = fields.Text("Resultado", readonly=True)
    assinaturas = fields.Text("Assinaturas publicadas", readonly=True)
