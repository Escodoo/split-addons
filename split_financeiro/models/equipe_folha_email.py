# pylint: disable=consider-merging-classes-inherited
"""E-mail de solicitação de nota fiscal da Equipe Folha.

Igual ao script do Google Sheets (Emails em Lote): um e-mail por pessoa, as
notas agrupadas por tomador (cores por empresa), o código de tributação
(CTN) numa caixa só quando é o mesmo em todas as notas da pessoa (senão,
dentro de cada nota), e "Seguir o padrão do mês anterior" quando não há
serviço. Diferenças: quem envia é quem clica (com cópia para
notasfiscais@splitstudio.tv) e a assinatura é "Depto. Financeiro Split".
"""

import html
import re

from odoo import _, fields, models
from odoo.exceptions import UserError

COPIA = "notasfiscais@splitstudio.tv"
ASSUNTO = "Solicitação de nota fiscal - Split"
IMG_BANNER = (
    "https://yt3.googleusercontent.com/MRm0ZSlYxLpCwlMpXgLWpVSwidwDOrClwBIpR-O4cYec0XYkiqsxqsWR77DA1V8"
    "Osq--7zXP=w1060-fcrop64=1,00005a57ffffa5a8-k-c0xffffffff-no-nd-rj"
)
# Arquivo do Drive do título ("SOLICITAÇÃO DE NOTA FISCAL"): precisa estar
# compartilhado como "Qualquer pessoa com o link".
IMG_TITULO = "https://lh3.googleusercontent.com/d/1XX2didGrlke5aSF4ZX52BgOnugG2zcDK"
SEM_CTN = "Seguir o padrão do mês anterior"

ANTON = (
    "font-family: 'Anton', Impact, 'Arial Black', sans-serif; font-weight: normal; "
    "text-shadow: none; -webkit-font-smoothing: antialiased;"
)
ARIAL = "font-family: Arial, Helvetica, sans-serif;"


def e(texto):
    return html.escape(str(texto or ""))


def cores_tomador(nome):
    nome = (nome or "").upper()
    if "SERVICE" in nome:
        return {"bg": "#FFF1E2", "text": "#003F59", "border": "#003F59"}
    if "INSTITUTO" in nome:
        return {"bg": "#A054A0", "text": "#FFFFFF", "border": "#A054A0"}
    if "ANIMATION" in nome:
        return {"bg": "#64C19B", "text": "#003F59", "border": "#64C19B"}
    return {"bg": "#6DCEF5", "text": "#003F59", "border": "#6DCEF5"}


def reais(valor):
    texto = f"{valor:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {texto}"


def cnpj_formatado(vat):
    d = re.sub(r"\D", "", vat or "")
    if len(d) == 14:
        return f"{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}"
    return vat or ""


def montar_email(primeiro_nome, notas):
    """notas: [{'tomador': {...}, 'rubrica', 'valor', 'ctn'}] na ordem das linhas."""
    total = len(notas)
    codigos = {n["ctn"] for n in notas}
    ctn_unico = next(iter(codigos)) if len(codigos) == 1 else None

    tomadores = []  # na ordem em que aparecem
    por_chave = {}
    for n in notas:
        t = n["tomador"]
        chave = f"{t['cnpj']}_{t['nome']}"
        if chave not in por_chave:
            por_chave[chave] = {**t, "notas": []}
            tomadores.append(por_chave[chave])
        por_chave[chave]["notas"].append(n)
    seq = 1
    for t in tomadores:
        for n in t["notas"]:
            n["num"] = seq
            seq += 1

    bloco_ctn = ""
    if ctn_unico:
        bloco_ctn = f"""
        <div style="background-color: #ECE956; border-radius: 8px; padding: 14px 16px;
        margin-bottom: 25px; font-size: 13px; color: #003F59; {ARIAL}">
          <div style="{ANTON} font-size: 17px; text-transform: uppercase;
          letter-spacing: 0.5px; margin-bottom: 4px; color: #003F59;">CÓDIGO DE
          TRIBUTAÇÃO NACIONAL (CTN):</div>
          <div style="font-size: 13px; line-height: 1.4; color: #003F59;
          {ARIAL}">{e(ctn_unico)}</div>
        </div>"""

    blocos = ""
    for t in tomadores:
        c = cores_tomador(t["nome"])
        titulo = "TOMADOR DO SERVIÇO"
        if len(tomadores) > 1:
            indices = [f"da {n['num']}ª" for n in t["notas"]]
            if len(indices) == 1:
                titulo += f" {indices[0]} NOTA"
            else:
                ult = indices.pop()
                titulo += f" {', '.join(indices)} e {ult} NOTA"
        blocos += f"""
        <div style="border: 2px solid {c['border']}; border-radius: 12px; margin-bottom:
        25px; overflow: hidden; background-color: #FFFFFF;">
          <div style="background-color: {c['bg']}; padding: 12px 18px; color:
          {c['text']}; {ANTON} font-size: 17px; letter-spacing: 0.5px; text-transform:
          uppercase;">
            {titulo}
          </div>
          <div style="padding: 18px; background-color: #FFFFFF; {ARIAL}">
            <p style="margin: 0 0 4px 0; font-weight: bold; color: #003F59; font-size:
            14px; {ARIAL}">{e(t['nome'])}</p>
            <p style="margin: 0 0 2px 0; color: #003F59; font-size: 13px;
            {ARIAL}">CNPJ: {e(t['cnpj'])}</p>"""
        if t.get("endereco"):
            blocos += (
                f'\n            <p style="margin: 0 0 2px 0; color: #003F59; '
                f'font-size: 13px; {ARIAL}">Endereço: {e(t["endereco"])}</p>'
            )
        if t.get("im"):
            blocos += (
                f'\n            <p style="margin: 0 0 2px 0; color: #003F59; '
                f'font-size: 13px; {ARIAL}">Inscrição Municipal: {e(t["im"])}</p>'
            )
        if t.get("telefone"):
            blocos += (
                f'\n            <p style="margin: 0; color: #003F59; font-size: 13px; '
                f'{ARIAL}">Telefone: {e(t["telefone"])}</p>'
            )
        blocos += (
            f'\n            <hr style="border: none; border-top: 1px dashed '
            f'{c["border"]}; margin: 15px 0;" />'
        )
        for n in t["notas"]:
            r_desc = (
                "Descrição da Nota:"
                if total == 1
                else f"Descrição da {n['num']}ª Nota:"
            )
            r_valor = "Valor da Nota:" if total == 1 else f"Valor da {n['num']}ª nota:"
            r_ctn = f"CÓDIGO DE TRIBUTAÇÃO NACIONAL (CTN) DA {n['num']}ª NOTA:"
            blocos += f"""
            <div style="margin-bottom: 20px; {ARIAL}">
              <p style="margin: 0 0 4px 0; font-weight: bold; color: #A054A0; font-size:
              13px; {ARIAL}">{r_desc}</p>
              <p style="margin: 0 0 8px 0; color: #003F59; font-size: 13px; line-height:
              1.4; {ARIAL}">{e(n['rubrica'])}</p>
              <p style="margin: 0 0 2px 0; font-weight: bold; color: #003F59; font-size:
              13px; {ARIAL}">{r_valor}</p>
              <p style="margin: 0 0 10px 0; color: #003F59; font-size: 13px;
              {ARIAL}">{e(n['valor'])}</p>"""
            if not ctn_unico:
                blocos += f"""
              <div style="background-color: #ECE956; border-radius: 6px; padding: 10px
              12px; margin-top: 8px; font-size: 12px; color: #003F59; {ARIAL}">
                <div style="{ANTON} font-size: 17px; text-transform: uppercase;
                letter-spacing: 0.5px; margin-bottom: 4px; color:
                #003F59;">{r_ctn}</div>
                <div style="font-size: 13px; line-height: 1.4; color: #003F59;
                {ARIAL}">{e(n['ctn'])}</div>
              </div>"""
            blocos += "\n            </div>"
        blocos += "\n          </div>\n        </div>"

    return f"""<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8">
  <link href="https://fonts.googleapis.com/css2?family=Anton&display=swap"
  rel="stylesheet">
</head>
<body style="margin: 0; padding: 20px; background-color: #FFF1E2; font-family: Arial,
Helvetica, sans-serif; color: #003F59;">
  <table align="center" border="0" cellpadding="0" cellspacing="0" width="100%"
  style="max-width: 650px; background-color: #FFFFFF; border-radius: 16px; border: 2px
  solid #003F59; overflow: hidden; box-shadow: 0 4px 12px rgba(0,63,89,0.08);">
    <tr>
      <td style="padding: 0; margin: 0; line-height: 0; font-size: 0;">
        <img src="{IMG_BANNER}" alt="Split Studio Header" width="100%" style="width:
        100%; height: auto; display: block; border: 0; border-top-left-radius: 14px;
        border-top-right-radius: 14px;" />
      </td>
    </tr>
    <tr>
      <td style="padding: 30px; {ARIAL}">
        <div style="margin-top: 0; margin-bottom: 22px; text-align: center;">
          <img src="{IMG_TITULO}" alt="SOLICITAÇÃO DE NOTA FISCAL" style="width: 100%;
          max-width: 480px; height: auto; display: inline-block; border: 0;" />
        </div>
        <p style="margin-top: 0; margin-bottom: 14px; font-size: 14px; font-weight:
        bold; color: #003F59; {ARIAL}">
          Olá, {e(primeiro_nome)}, espero que você esteja bem!
        </p>
        <p style="margin-top: 0; margin-bottom: 14px; font-size: 13px; line-height: 1.5;
        color: #003F59; {ARIAL}">
          Gostaria de solicitar a emissão de nota fiscal. Favor preencher todas as
          informações solicitadas e, se possível, enviar a nota ainda hoje.
        </p>
        <p style="margin-top: 0; margin-bottom: 22px; font-size: 13px; color: #003F59;
        {ARIAL}">
          Favor enviar suas notas para <a href="mailto:{COPIA}" style="color: #EF5B82;
          font-weight: bold; text-decoration: none; {ARIAL}">{COPIA}</a>
        </p>
        <div style="background-color: #FFF1E2; border-radius: 10px; padding: 18px;
        margin-bottom: 22px; {ARIAL}">
          <p style="margin: 0 0 10px 0; font-weight: bold; color: #003F59; font-size:
          13px; {ARIAL}">Lembre-se de me enviar seus dados bancários completos:</p>
          <p style="margin: 4px 0; font-size: 12px; color: #003F59; {ARIAL}">Nome do
          Banco:</p>
          <p style="margin: 4px 0; font-size: 12px; color: #003F59; {ARIAL}">Nº da
          Agência:</p>
          <p style="margin: 4px 0; font-size: 12px; color: #003F59; {ARIAL}">Nº da
          Conta:</p>
          <p style="margin: 4px 0; font-size: 12px; color: #003F59; {ARIAL}">CPF ou
          CNPJ:</p>
          <p style="margin: 10px 0 0 0; font-weight: bold; color: red; font-size: 12px;
          {ARIAL}">Chave Pix (obrigatório)</p>
        </div>
        <div style="background-color: #003F59; color: #FFF1E2; border-radius: 8px;
        padding: 14px 16px; margin-bottom: 25px; font-size: 12px; line-height: 1.4;
        {ARIAL}">
          <div style="{ANTON} font-size: 17px; letter-spacing: 0.5px; text-transform:
          uppercase; margin-bottom: 4px;">DATA DE COMPETÊNCIA:</div>
          Deve ser obrigatoriamente a data que você está emitindo a nota,
          independentemente do mês ou dia no qual o serviço foi prestado.
        </div>
        {bloco_ctn}
        {blocos}
        <p style="margin-top: 20px; margin-bottom: 15px; font-size: 13px; color:
        #003F59; {ARIAL}">
          Qualquer dúvida estou à disposição.
        </p>
        <p style="margin: 0; font-size: 13px; font-weight: bold; color: #003F59;
        {ARIAL}">
          Atenciosamente,<br>Depto. Financeiro Split
        </p>
      </td>
    </tr>
  </table>
</body>
</html>"""


class ResCompany(models.Model):
    _inherit = "res.company"

    split_endereco_nota = fields.Char(
        "Endereço (solicitação de nota)",
        help="Como aparece no e-mail de solicitação de nota, ex.: Rua Wanderley 947, "
        "Perdizes, São Paulo-SP, 05011-001.",
    )
    split_inscricao_municipal = fields.Char("Inscrição municipal")
    split_telefone_nota = fields.Char("Telefone (solicitação de nota)")


class SplitFolhaLinha(models.Model):
    _inherit = "split.folha.linha"

    email_enviado_em = fields.Datetime("E-mail enviado em", readonly=True, copy=False)
    email_enviado_por = fields.Many2one(
        "res.users", "E-mail enviado por", readonly=True, copy=False
    )

    def _split_dados_tomador(self):
        t = self.tomador_id
        return {
            "nome": (t.partner_id.name or t.name or "").upper(),
            "cnpj": cnpj_formatado(t.vat),
            "endereco": t.split_endereco_nota or "",
            "im": t.split_inscricao_municipal or "",
            "telefone": t.split_telefone_nota or t.phone or "",
        }

    def action_enviar_email(self):
        """Um e-mail por pessoa com as linhas selecionadas (liberadas, ou já
        enviadas que pedem reenvio). Quem envia é o usuário logado."""
        usuario = self.env.user
        remetente = (usuario.email or "").strip()
        if not remetente or "@" not in remetente:
            raise UserError(
                _(
                    "Seu usuário não tem e-mail. Preencha em Preferências antes de "
                    "enviar."
                )
            )
        enviados, nao = [], []
        pessoas = {}
        for lin in self.sorted(lambda x: (x.nome or "", x.id)):
            if not (
                lin.status == "liberado"
                or (lin.status == "email" and lin.reenviar_email)
            ):
                nao.append(
                    f"- {lin.nome} ({lin.budget}): status "
                    f"{dict(lin._fields['status'].selection).get(lin.status)}"
                )
                continue
            if lin.partner_id.split_sem_email_folha:
                nao.append(
                    f"- {lin.nome} ({lin.budget}): restrito, sem solicitação por "
                    f"e-mail (o financeiro preenche)"
                )
                continue
            if not lin.email or "@" not in lin.email:
                nao.append(f"- {lin.nome} ({lin.budget}): sem e-mail no cadastro")
                continue
            if not lin.tomador_id:
                nao.append(
                    f"- {lin.nome} ({lin.budget}): sem tomador (escolha a conta "
                    f"bancária)"
                )
                continue
            pessoas.setdefault(lin.email.strip().lower(), []).append(lin)

        for email, linhas in pessoas.items():
            primeira = linhas[0]
            nome = (primeira.creditos or primeira.nome or "").strip()
            notas = [
                {
                    "tomador": lin._split_dados_tomador(),
                    "rubrica": lin.rubrica or "",
                    "valor": reais(lin.valor_bruto),
                    "ctn": (lin.codigo_tributacao or "").strip() or SEM_CTN,
                }
                for lin in linhas
            ]
            corpo = montar_email(nome.split(" ")[0] if nome else "", notas)
            mail = (
                self.env["mail.mail"]
                .sudo()
                .create(
                    {
                        "subject": ASSUNTO,
                        "body_html": corpo,
                        "email_from": usuario.email_formatted or remetente,
                        "email_to": email,
                        "email_cc": COPIA,
                        "auto_delete": False,
                    }
                )
            )
            mail.send(raise_exception=False)
            if mail.state == "exception":
                motivo = (mail.failure_reason or "erro no envio").split("\n")[0]
                for lin in linhas:
                    nao.append(f"- {lin.nome} ({lin.budget}): {motivo}")
                continue
            agora = fields.Datetime.now()
            for lin in linhas:
                lin.write(
                    {
                        "status": "email",
                        "reenviar_email": False,
                        "email_enviado_em": agora,
                        "email_enviado_por": usuario.id,
                    }
                )
                lin.message_post(
                    body=f"Solicitação de nota enviada por {usuario.name} para {email}."
                )
            enviados.append(f"- {nome} ({email}): {len(linhas)} nota(s)")

        texto = (
            f"{len(enviados)} e-mail(s) enviado(s), com cópia para {COPIA}.\n"
            + "\n".join(enviados)
        )
        if nao:
            texto += f"\n\nNão enviados ({len(nao)}):\n" + "\n".join(nao)
        resultado = self.env["split.folha.envio"].create({"resultado": texto})
        return {
            "type": "ir.actions.act_window",
            "res_model": "split.folha.envio",
            "res_id": resultado.id,
            "view_mode": "form",
            "target": "new",
            "name": _("Solicitação de nota fiscal"),
        }


class SplitFolhaEnvio(models.TransientModel):
    _name = "split.folha.envio"
    _description = "Equipe Folha - resultado do envio de e-mails"

    resultado = fields.Text(readonly=True)
