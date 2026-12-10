"""Configuração da Split Studio Produções Audiovisuais Ltda (Split BR).

Roda sobre o pacote do Brasil já instalado na empresa:
- cria o plano de contas gerencial da Split (mesmos códigos da LLC e da Canada
  quando o conceito é o mesmo);
- deixa obsoletas as contas genéricas do pacote que não serão usadas;
- cria os diários de todas as contas da Studio: ativas em uso, encerradas arquivadas
  (para o histórico entrar depois). Nenhum diário fica amarrado a projeto;
- cria os budgets que ainda faltam no Odoo (a partir da base do site) e só preenche
  campos vazios dos que já existem.
Pode rodar de novo: o que já existe é mantido.
"""

import csv
import io

from odoo import _, fields, models
from odoo.exceptions import UserError
from odoo.tools import file_open

# (código, nome, tipo, conciliável)
CONTAS_BR = [
    ("101400", "Caixa (fundo fixo)", "asset_cash", False),
    ("101900", "Transferências entre contas", "asset_current", True),
    ("112100", "Clientes - mercado interno", "asset_receivable", True),
    ("112200", "Clientes - mercado externo", "asset_receivable", True),
    ("112300", "Clientes - empresas do grupo", "asset_receivable", True),
    ("113100", "PIS a recuperar", "asset_current", False),
    ("113200", "COFINS a recuperar", "asset_current", False),
    ("113300", "CBS a recuperar", "asset_current", False),
    ("113400", "IBS a recuperar", "asset_current", False),
    ("113500", "IRRF a compensar", "asset_current", False),
    ("113600", "CSLL, PIS e COFINS retidos a compensar", "asset_current", False),
    ("113700", "IRPJ e CSLL pagos por estimativa", "asset_current", False),
    ("113800", "Outros impostos a recuperar", "asset_current", False),
    ("114100", "Adiantamentos a fornecedores", "asset_current", True),
    ("114200", "Adiantamentos a colaboradores", "asset_current", True),
    ("115100", "Mútuo a receber - Split Animation", "asset_current", True),
    ("115200", "Mútuo a receber - Split Service", "asset_current", True),
    ("115300", "Mútuo a receber - Instituto Split", "asset_current", True),
    ("115400", "Mútuo a receber - Split USA / Split Canada", "asset_current", True),
    ("115500", "Mútuo a receber - sócios", "asset_current", True),
    ("118100", "Despesas antecipadas", "asset_prepayments", False),
    ("121100", "Depósitos e cauções", "asset_non_current", False),
    ("131100", "Máquinas e equipamentos", "asset_fixed", False),
    ("131200", "Computadores e periféricos", "asset_fixed", False),
    ("131300", "Móveis e utensílios", "asset_fixed", False),
    ("131400", "Instalações e benfeitorias", "asset_fixed", False),
    ("131900", "(-) Depreciação acumulada", "asset_fixed", False),
    ("141100", "Softwares, marcas e patentes", "asset_non_current", False),
    ("141900", "(-) Amortização acumulada", "asset_non_current", False),
    ("142100", "Investimentos em projetos e participações", "asset_non_current", False),
    ("201100", "Fornecedores - mercado interno", "liability_payable", True),
    ("201200", "Fornecedores - exterior", "liability_payable", True),
    ("202100", "Cartão de crédito BB final 6496", "liability_credit_card", True),
    ("202200", "Cartão de crédito BB final 2603", "liability_credit_card", True),
    ("202300", "Cartão de crédito BB final 7910", "liability_credit_card", True),
    ("211100", "PIS a recolher", "liability_current", True),
    ("211200", "COFINS a recolher", "liability_current", True),
    ("211300", "IRPJ a recolher", "liability_current", True),
    ("211400", "CSLL a recolher", "liability_current", True),
    ("211500", "ISS a recolher", "liability_current", True),
    ("211600", "ISS retido a recolher", "liability_current", True),
    ("211700", "IRRF retido de serviços a recolher", "liability_current", True),
    ("211800", "PIS/COFINS/CSLL retidos a recolher", "liability_current", True),
    ("211900", "INSS retido a recolher", "liability_current", True),
    ("212100", "IRRF sobre folha e pró-labore a recolher", "liability_current", True),
    ("212200", "Parcelamentos de tributos", "liability_current", True),
    ("212300", "CBS a recolher", "liability_current", True),
    ("212400", "IBS a recolher", "liability_current", True),
    ("213100", "Salários a pagar", "liability_current", True),
    ("213200", "Pró-labore a pagar", "liability_current", True),
    ("213300", "Férias e encargos a pagar (provisão)", "liability_current", True),
    ("213400", "13º salário e encargos a pagar (provisão)", "liability_current", True),
    ("213500", "Rescisões a pagar", "liability_current", True),
    ("214100", "INSS a recolher (folha)", "liability_current", True),
    ("214200", "FGTS a recolher", "liability_current", True),
    ("215100", "Reembolsos a pagar", "liability_current", True),
    ("215900", "Outras contas a pagar", "liability_current", True),
    ("216100", "Adiantamentos de clientes", "liability_current", True),
    (
        "216200",
        "Recursos de projetos incentivados a executar",
        "liability_current",
        True,
    ),
    ("217100", "Mútuo a pagar - Split Animation", "liability_current", True),
    ("217200", "Mútuo a pagar - Split Service", "liability_current", True),
    ("217300", "Mútuo a pagar - Instituto Split", "liability_current", True),
    ("217400", "Mútuo a pagar - Split USA / Split Canada", "liability_current", True),
    ("221100", "Débitos com sócios e administradores", "liability_non_current", True),
    (
        "221200",
        "Parcelamentos de tributos - longo prazo",
        "liability_non_current",
        True,
    ),
    ("301100", "Capital social", "equity", False),
    ("301200", "(-) Capital a integralizar", "equity", False),
    ("302100", "Reservas de lucros", "equity", False),
    ("303100", "Lucros ou prejuízos acumulados", "equity", False),
    ("304100", "(-) Lucros distribuídos", "equity", False),
    ("400100", "Receita de serviços - mercado interno", "income", False),
    ("400200", "Receita de serviços - mercado externo", "income", False),
    ("400300", "Receita de projetos incentivados", "income", False),
    ("400400", "Receita de cursos", "income", False),
    ("409100", "(-) PIS sobre receita", "income", False),
    ("409200", "(-) COFINS sobre receita", "income", False),
    ("409300", "(-) ISS sobre serviços", "income", False),
    ("409400", "(-) CBS sobre receita", "income", False),
    ("409500", "(-) IBS sobre receita", "income", False),
    ("409600", "(-) Simples Nacional", "income", False),
    ("409700", "(-) Cancelamentos e devoluções", "income", False),
    ("440100", "Rendimentos de aplicações financeiras", "income_other", False),
    ("440200", "Juros e outras receitas financeiras", "income_other", False),
    ("440300", "Variação cambial ativa", "income_other", False),
    ("460100", "Créditos de PIS", "income_other", False),
    ("460200", "Créditos de COFINS", "income_other", False),
    ("460300", "Venda de bens do ativo", "income_other", False),
    ("460400", "Outras receitas", "income_other", False),
    ("510100", "Serviços de terceiros - PJ", "expense_direct_cost", False),
    ("510200", "Serviços de pessoa física (RPA)", "expense_direct_cost", False),
    (
        "510300",
        "Outros custos de produção (equipamentos, materiais, licenças)",
        "expense_direct_cost",
        False,
    ),
    ("610100", "Pró-labore", "expense", False),
    ("610200", "Salários", "expense", False),
    ("610300", "Férias", "expense", False),
    ("610400", "13º salário", "expense", False),
    ("610500", "Rescisões e indenizações", "expense", False),
    ("610700", "INSS patronal", "expense", False),
    ("610800", "FGTS", "expense", False),
    ("610900", "Vale-transporte", "expense", False),
    ("611000", "Vale-refeição e alimentação", "expense", False),
    ("611100", "Assistência médica e odontológica", "expense", False),
    ("611900", "Outras despesas com pessoal", "expense", False),
    ("620100", "Serviços de terceiros - PJ (despesa)", "expense", False),
    ("620200", "Serviços de pessoa física (RPA) (despesa)", "expense", False),
    ("640100", "Publicidade e marketing", "expense", False),
    ("640200", "Tarifas bancárias", "expense", False),
    ("640300", "Assessoria contábil", "expense", False),
    ("640310", "Assessoria jurídica", "expense", False),
    ("640320", "Consultorias e outras assessorias", "expense", False),
    ("640400", "Softwares e assinaturas", "expense", False),
    ("640500", "Telefone e internet", "expense", False),
    ("640600", "Aluguel e condomínio", "expense", False),
    ("640700", "Seguros", "expense", False),
    ("640800", "Viagens", "expense", False),
    ("640810", "Transporte local e estacionamento", "expense", False),
    ("640900", "Alimentação e refeições", "expense", False),
    ("641000", "Material de uso e consumo", "expense", False),
    ("641100", "Água e esgoto", "expense", False),
    ("641110", "Energia elétrica", "expense", False),
    ("641200", "Correios e fretes", "expense", False),
    ("641300", "Taxas, associações e anuidades", "expense", False),
    ("641400", "Manutenção, limpeza e segurança", "expense", False),
    ("641500", "Aluguel de equipamentos", "expense", False),
    ("641600", "Confraternizações", "expense", False),
    ("641800", "Cursos e treinamentos", "expense", False),
    ("641900", "Comissões e representação comercial", "expense", False),
    ("641950", "Benefícios para PJ", "expense", False),
    ("642000", "Despesas diversas", "expense", False),
    ("650100", "Depreciação e amortização", "expense_depreciation", False),
    ("660100", "Juros e multas", "expense", False),
    ("660200", "IOF", "expense", False),
    ("660300", "Despesas de câmbio", "expense", False),
    ("660400", "Variação cambial passiva", "expense", False),
    ("660500", "Anuidades e taxas de cartão", "expense", False),
    ("670100", "IRPJ", "expense", False),
    ("670200", "CSLL", "expense", False),
    ("670300", "IPTU e taxas municipais (TFE)", "expense", False),
    ("670400", "Outros tributos", "expense", False),
    ("690100", "Brindes, homenagens e doações (indedutível)", "expense", False),
    ("690200", "Outras despesas indedutíveis", "expense", False),
]

# Contas do plano anterior que saíram: apagadas se não tiverem lançamento.
CONTAS_REMOVIDAS = [
    "114300",
    "141200",
    "304200",
    "510110",
    "510120",
    "510130",
    "510140",
    "510150",
    "510160",
    "510170",
    "610600",
    "611200",
    "611300",
    "640210",
    "640820",
    "641010",
    "641310",
    "641700",
    "670500",
]

# (nome, código, conta, nome da conta, tipo, moeda, número, ativa, conta principal,
# projeto, prefixo do extrato)
DIARIOS_BR = [
    (
        "BB 4057-6 - Bad Hair Day",
        "B4057",
        "101201",
        "BB 4057-6 - Bad Hair Day",
        "bank",
        None,
        "4057-6",
        False,
        "4057-6",
        "",
        "BB-4057-6",
    ),
    (
        "Inter 5448728-5 - Studio Pagamento",
        "I5448",
        "101101",
        "INTER 5448728-5 - Studio Pagamento",
        "bank",
        None,
        "5448728-5",
        True,
        "5448728-5",
        "",
        "INTER-5448728-5",
    ),
    (
        "BB 2009-5 - Studio Recebimento",
        "B2009",
        "101102",
        "BB 2009-5 - Studio Recebimento",
        "bank",
        None,
        "2009-5",
        True,
        "2009-5",
        "",
        "BB-2009-5",
    ),
    (
        "BB 2247-0 - Studio Recebimento",
        "B2247",
        "101103",
        "BB 2247-0 - Studio Recebimento",
        "bank",
        None,
        "2247-0",
        False,
        "2247-0",
        "",
        "BB-2247-0",
    ),
    (
        "BB 4607-8 - Boomies",
        "B4607",
        "101202",
        "BB 4607-8 - Boomies",
        "bank",
        None,
        "4607-8",
        False,
        "4607-8",
        "20-SPLIT_FSA-BOOMIES-SERIE_GAME",
        "BB-4607-8",
    ),
    (
        "Santander 13005132-1 - Studio Gerenciamento",
        "S1300",
        "101104",
        "SANTANDER 13005132-1 - Studio Gerenciamento",
        "bank",
        None,
        "13005132-1",
        False,
        "13005132-1",
        "",
        "SANTANDER-13005132-1",
    ),
    (
        "BB 4212-9 - Qual é Broto",
        "B4212",
        "101203",
        "BB 4212-9 - Qual é Broto",
        "bank",
        None,
        "4212-9",
        False,
        "4212-9",
        "",
        "BB-4212-9",
    ),
    (
        "BB 4213-7 - Wizavior",
        "B4213",
        "101204",
        "BB 4213-7 - Wizavior",
        "bank",
        None,
        "4213-7",
        False,
        "4213-7",
        "",
        "BB-4213-7",
    ),
    (
        "BB 2077-X - Weeboom 1",
        "B2077",
        "101205",
        "BB 2077-X - Weeboom 1",
        "bank",
        None,
        "2077-X",
        False,
        "2077-X",
        "",
        "BB-2077-X",
    ),
    (
        "Caixa (fundo fixo) - Studio",
        "CAIXA",
        "101400",
        None,
        "cash",
        None,
        None,
        False,
        "",
        "",
        "CAIXA",
    ),
    (
        "BB 4917-4 - Weeboom 2 - Captação",
        "B4917",
        "101206",
        "BB 4917-4 - Weeboom 2 - Captação",
        "bank",
        None,
        "4917-4",
        True,
        "4917-4",
        "",
        "BB-4917-4",
    ),
    (
        "BB 4918-2 - Weeboom 2 - Movimentação",
        "B4918",
        "101207",
        "BB 4918-2 - Weeboom 2 - Movimentação",
        "bank",
        None,
        "4918-2",
        False,
        "4918-2",
        "22-WRNR_ART39-WEEBOOM-SERIE2",
        "BB-4918-2",
    ),
    (
        "BB 9565-6 - Vaca Spcine",
        "B9565",
        "101208",
        "BB 9565-6 - Vaca Spcine",
        "bank",
        None,
        "9565-6",
        False,
        "9565-6",
        "23-SPLIT_SPCINE-VACA-CURTA",
        "BB-9565-6",
    ),
    (
        "BB 9609-1 - ATS Proac",
        "B9609",
        "101209",
        "BB 9609-1 - ATS Proac",
        "bank",
        None,
        "9609-1",
        False,
        "9609-1",
        "23-SPLIT_PROAC-ATS-GAME",
        "BB-9609-1",
    ),
    (
        "BB 10017-X - Spcine - Split Academia",
        "B1001",
        "101210",
        "BB 10017-X - Spcine - Split Academia",
        "bank",
        None,
        "10017-X",
        False,
        "10017-X",
        "24-SPLIT_SPCINE-ACADEMIA-CURSO",
        "BB-10017-X",
    ),
    (
        "BB 7087-4 - Games",
        "B7087",
        "101105",
        "BB 7087-4 - Games",
        "bank",
        None,
        "7087-4",
        True,
        "7087-4",
        "",
        "BB-7087-4",
    ),
    (
        "BB 10444-2 - ATS LPG SP",
        "B1044",
        "101211",
        "BB 10444-2 - ATS LPG SP",
        "bank",
        None,
        "10444-2",
        False,
        "10444-2",
        "24-SPLIT_LPGSP-ATS-GAME",
        "BB-10444-2",
    ),
    (
        "BB 10736-0 - ATS Spcine",
        "B1073",
        "101212",
        "BB 10736-0 - ATS Spcine",
        "bank",
        None,
        "10736-0",
        False,
        "10736-0",
        "24-SPLIT_SPCINE-ATS-GAME",
        "BB-10736-0",
    ),
    (
        "BB 10881-2 - ATS Ruth",
        "B1088",
        "101213",
        "BB 10881-2 - ATS Ruth",
        "bank",
        None,
        "10881-2",
        True,
        "10881-2",
        "24-SPLIT_RUTH-ATS-FILME",
        "BB-10881-2",
    ),
    (
        "BB 7368-7 - Curso Storyboard",
        "B7368",
        "101214",
        "BB 7368-7 - Curso Storyboard",
        "bank",
        None,
        "7368-7",
        False,
        "7368-7",
        "25-SPLIT_SPCINE-CSNV-CURSO",
        "BB-7368-7",
    ),
    (
        "Mercado Pago 1130616800-6 - Mercado Pago",
        "MPAGO",
        "101106",
        "MERCADO PAGO 1130616800-6 - Mercado Pago",
        "bank",
        None,
        "1130616800-6",
        True,
        "1130616800-6",
        "",
        "MERCADOPAGO-1130616800-6",
    ),
    (
        "BTG 009251400 - BTG",
        "BTG",
        "101107",
        "BTG 009251400 - BTG",
        "bank",
        None,
        "009251400",
        True,
        "009251400",
        "",
        "BTG-009251400",
    ),
    (
        "Cartão BB 6496 - Studio",
        "C6496",
        "202100",
        None,
        "credit",
        None,
        None,
        True,
        "Cartão 6496 - Studio",
        "",
        "CARTAO-6496",
    ),
    (
        "Cartão BB 2603 - Studio",
        "C2603",
        "202200",
        None,
        "credit",
        None,
        None,
        True,
        "Cartão 2603 (antigo 6543) - Studio",
        "",
        "CARTAO-2603",
    ),
    (
        "Cartão BB 7910 - Studio",
        "C7910",
        "202300",
        None,
        "credit",
        None,
        None,
        True,
        "Cartão 7910 - Studio",
        "",
        "CARTAO-7910",
    ),
    (
        "BB 2009-5 - INV - Studio Recebimento - Investimento",
        "A2009",
        "101301",
        "BB 2009-5 - INV - Studio Recebimento - Investimento",
        "bank",
        None,
        None,
        True,
        "2009-5",
        "",
        "BB-2009-5-INV",
    ),
    (
        "BB 10736-0 - INV - ATS Spcine -  Investimento",
        "A1073",
        "101302",
        "BB 10736-0 - INV - ATS Spcine -  Investimento",
        "bank",
        None,
        None,
        False,
        "10736-0",
        "",
        "BB-10736-0-INV",
    ),
    (
        "BB 7368-7 - INV - Curso Storyboard - Investimento",
        "A7368",
        "101303",
        "BB 7368-7 - INV - Curso Storyboard - Investimento",
        "bank",
        None,
        None,
        False,
        "7368-7",
        "25-SPLIT_SPCINE-CSNV-CURSO",
        "BB-7368-7-INV",
    ),
    (
        "BB 10881-2 - INV - ATS Ruth - Investimento",
        "A1088",
        "101304",
        "BB 10881-2 - INV - ATS Ruth - Investimento",
        "bank",
        None,
        None,
        True,
        "10881-2",
        "24-SPLIT_RUTH-ATS-FILME",
        "BB-10881-2-INV",
    ),
    (
        "BB 7087-4 - INV - CDB - Games - Investimento - CDB DI",
        "C7087",
        "101305",
        "BB 7087-4 - INV - CDB - Games - Investimento - CDB DI",
        "bank",
        None,
        None,
        True,
        "7087-4",
        "",
        "BB-7087-4-INV-CDB",
    ),
    (
        "BB 7087-4 - INV - RendeFacil - Games - Investimento - RendeFácil",
        "R7087",
        "101306",
        "BB 7087-4 - INV - RendeFacil - Games - Investimento - RendeFácil",
        "bank",
        None,
        None,
        True,
        "7087-4",
        "",
        "BB-7087-4-INV-RENDEFACIL",
    ),
    (
        "Wise 39693304 - Wise Studio BR - BRL",
        "WBRL",
        "101108",
        "WISE BRASIL 39693304 - Wise Studio BR - BRL",
        "bank",
        None,
        "39693304",
        True,
        "39693304",
        "",
        "WISE-39693304",
    ),
    (
        "Wise 211420974641 - Wise Studio BR - USD",
        "WUSD",
        "101109",
        "WISE BRASIL 211420974641 - Wise Studio BR - USD",
        "bank",
        "USD",
        "211420974641",
        True,
        "211420974641",
        "",
        "WISE-211420974641",
    ),
    (
        "Wise 200117556503 - Wise Studio BR - CAD",
        "WCAD",
        "101110",
        "WISE BRASIL 200117556503 - Wise Studio BR - CAD",
        "bank",
        "CAD",
        "200117556503",
        True,
        "200117556503",
        "",
        "WISE-200117556503",
    ),
    (
        "Wise BE16 9051 7362 7074 - Wise Studio BR - EUR",
        "WEUR",
        "101111",
        "WISE BRASIL BE16 9051 7362 7074 - Wise Studio BR - EUR",
        "bank",
        "EUR",
        "BE16 9051 7362 7074",
        True,
        "BE16 9051 7362 7074",
        "",
        "WISE-BE16905173627074",
    ),
]

# Modelo de extrato (CSV) de cada banco, pelo começo do prefixo do diário.
MODELOS_POR_PREFIXO = (
    ("BB-", "split_financeiro.split_mapping_bb_cc"),
    ("INTER-", "split_financeiro.split_mapping_inter_cc"),
    ("MERCADOPAGO-", "split_financeiro.split_mapping_mercadopago"),
)
NOME_REGRA_RENDE_FACIL = "BB - Rende Fácil (conta corrente <> investimento)"
CONTA_TRANSFERENCIA_BR = "101900"

# Transferências que os bancos mostram pelo nome (budget IGNORAR em todas).
# (nome da regra, texto no rótulo, conta, sentido, só BB?)
#   sentido: both = entrada e saída; amount_paid = saída; amount_received = entrada.
# Mesma empresa (Split Studio): 101900. Outra empresa do grupo: mútuo —
# saída = a Studio empresta (a receber, 115x); entrada = a empresa devolve
# (sai do a receber, 115x). Se for empréstimo novo para a Studio, troque a
# conta na conciliação para o mútuo a pagar (217x).
REGRAS_TRANSFERENCIA_BR = [
    (NOME_REGRA_RENDE_FACIL, "Rende F", "101900", "both", True),
    (
        "Studio <> Studio (SPLIT STUDIO PRODUCOES)",
        "SPLIT STUDIO PRODUCOES",
        "101900",
        "both",
        False,
    ),
    ("Studio <> Studio (SPLIT S P A)", "SPLIT S P A", "101900", "both", False),
    (
        "Studio <> Studio (SPLIT ENTRE FSA - BB 10881-2)",
        "SPLIT ENTRE FSA",
        "101900",
        "both",
        False,
    ),
    (
        "Mútuo - Split Animation (saída)",
        "SPLIT ANIMATION",
        "115100",
        "amount_paid",
        False,
    ),
    (
        "Mútuo - Split Animation (entrada)",
        "SPLIT ANIMATION",
        "115100",
        "amount_received",
        False,
    ),
    ("Mútuo - Split Service (saída)", "SPLIT SERVICE", "115200", "amount_paid", False),
    (
        "Mútuo - Split Service (entrada)",
        "SPLIT SERVICE",
        "115200",
        "amount_received",
        False,
    ),
    (
        "Mútuo - Instituto Split (saída)",
        "INSTITUTO DE INOVACAO",
        "115300",
        "amount_paid",
        False,
    ),
    (
        "Mútuo - Instituto Split (entrada)",
        "INSTITUTO DE INOVACAO",
        "115300",
        "amount_received",
        False,
    ),
    (
        "Mútuo - Split USA (saída)",
        "SPLIT STUDIO INTERNATIONAL",
        "115400",
        "amount_paid",
        False,
    ),
    (
        "Mútuo - Split Canada (saída)",
        "SPLIT STUDIO CANADA",
        "115400",
        "amount_paid",
        False,
    ),
    # Entrada vinda da SplitUS/SplitCA não é mútuo: é o pagamento da NF e do
    # recibo (112300), feito no "Recebimento na SplitBR" (fase 3.3).
]
# Contas que não são despesa nem receita (não exigem justificativa).
CONTAS_TECNICAS_BR = (
    "101900",
    "115100",
    "115200",
    "115300",
    "115400",
    "115500",
    "217100",
    "217200",
    "217300",
    "217400",
)


def extratos_e_regras_br(env, empresa):  # noqa: C901
    """Escolhe o modelo de extrato de cada diário da Split BR, deixa a 101900
    como conta de transferência e cria as regras de transferência e mútuo.
    Pode rodar quantas vezes quiser: só completa e corrige o que falta."""
    rel = []
    Diario = env["account.journal"].sudo().with_context(active_test=False)
    Conta = env["account.account"].sudo().with_company(empresa)
    dom_empresa = [("company_ids", "in", empresa.id)]
    por_codigo = {d[1]: d[10] for d in DIARIOS_BR}
    contas_bb, todos_bancos = Diario.browse(), Diario.browse()
    for diario in Diario.search(
        [("company_id", "=", empresa.id), ("type", "=", "bank")]
    ):
        prefixo = por_codigo.get(diario.code) or diario.split_prefixo or ""
        if diario.active:
            todos_bancos |= diario
        if "-INV" in prefixo:
            continue  # investimentos: extrato em PDF (leitor próprio)
        for comeco, xmlid in MODELOS_POR_PREFIXO:
            if prefixo.startswith(comeco):
                modelo = env.ref(xmlid, raise_if_not_found=False)
                if modelo and not diario.split_sheet_mapping_id:
                    diario.split_sheet_mapping_id = modelo
                    rel.append(
                        f"Diário {diario.name}: modelo de extrato {modelo.name}."
                    )
                if comeco == "BB-" and diario.active:
                    contas_bb |= diario
                break

    # Contas técnicas (transferência e mútuo): sem justificativa.
    for codigo in CONTAS_TECNICAS_BR:
        conta = Conta.search(dom_empresa + [("code", "=", codigo)], limit=1)
        if conta and not conta.split_conta_tecnica:
            conta.split_conta_tecnica = True

    # 101900 passa a ser a conta de transferência da empresa (no lugar da
    # genérica do pacote), inclusive nas regras que já usavam a antiga.
    transferencia = Conta.search(
        dom_empresa + [("code", "=", CONTA_TRANSFERENCIA_BR)], limit=1
    )
    Regra = env["account.reconcile.model"].sudo().with_company(empresa)
    if transferencia and empresa.transfer_account_id != transferencia:
        antiga = empresa.transfer_account_id
        empresa.transfer_account_id = transferencia
        rel.append(
            f"Conta de transferência da empresa: agora {CONTA_TRANSFERENCIA_BR} "
            f"{transferencia.name}."
        )
        if antiga:
            linhas = (
                env["account.reconcile.model.line"]
                .sudo()
                .search(
                    [
                        ("model_id.company_id", "=", empresa.id),
                        ("account_id", "=", antiga.id),
                    ]
                )
            )
            if linhas:
                linhas.write({"account_id": transferencia.id})
                rel.append(
                    f"{len(linhas)} linha(s) de regra trocadas para "
                    f"{CONTA_TRANSFERENCIA_BR}."
                )

    ignorar = (
        env["account.analytic.account"]
        .sudo()
        .with_context(active_test=False)
        .search([("name", "=ilike", "IGNORAR")], limit=1)
    )
    if not ignorar:
        rel.append("Atenção: budget IGNORAR não encontrado; regras sem budget.")
    for nome, texto, codigo, sentido, so_bb in REGRAS_TRANSFERENCIA_BR:
        diarios = contas_bb if so_bb else todos_bancos
        conta = Conta.search(dom_empresa + [("code", "=", codigo)], limit=1)
        if not diarios or not conta:
            if not conta:
                rel.append(
                    f"Atenção: conta {codigo} não encontrada; regra {nome} não criada."
                )
            continue
        existente = Regra.search(
            [("company_id", "=", empresa.id), ("name", "=", nome)], limit=1
        )
        if existente:
            errada = existente.line_ids.filtered(lambda lin: lin.account_id != conta)  # noqa: B023
            if errada:
                errada.write({"account_id": conta.id})
                rel.append(f"Regra {nome}: conta corrigida para {codigo}.")
            continue
        linha = {"account_id": conta.id, "amount_type": "percentage", "label": nome}
        if "amount_string" in env["account.reconcile.model.line"]._fields:
            linha["amount_string"] = "100"
        else:
            linha["amount"] = 100
        if ignorar:
            linha["analytic_distribution"] = {str(ignorar.id): 100}
        Regra.create(
            {
                "name": nome,
                "company_id": empresa.id,
                "rule_type": "writeoff_suggestion",
                "match_journal_ids": [(6, 0, diarios.ids)],
                "match_nature": sentido,
                "match_label": "contains",
                "match_label_param": texto,
                "line_ids": [(0, 0, linha)],
            }
        )
        rel.append(f"Regra criada: {nome} → {codigo} {conta.name}.")
    return rel


CAMPOS_BUDGET = {
    "natureza": "split_natureza",
    "situacao": "split_situacao",
    "unid_negocio": "split_unid_negocio",
    "budget_geral": "split_budget_geral",
    "empresa": "split_empresa",
    "projeto": "split_projeto",
    "tipo": "split_tipo",
    "email_com_acesso": "split_emails_acesso",
}


class SplitBrasilSetup(models.TransientModel):
    _name = "split.brasil.setup"
    _description = "Configurar Split BR"

    company_id = fields.Many2one(
        "res.company", "Empresa", required=True, default=lambda self: self.env.company
    )
    resultado = fields.Text(readonly=True)

    def action_configurar(self):  # noqa: C901
        self.ensure_one()
        empresa = self.company_id
        if empresa.currency_id.name != "BRL":
            raise UserError(
                _("A empresa escolhida não está em BRL. Confira se é a Split BR.")
            )
        if not empresa.chart_template:
            raise UserError(
                _(
                    "Instale antes o pacote do Brasil: Faturamento → Configuração → "
                    "Configurações → Localização fiscal."
                )
            )
        Conta = self.env["account.account"].with_company(empresa)
        dom = [("company_ids", "in", empresa.id)]
        rel, nossas, criadas = [], self.env["account.account"], 0

        # 1. Plano de contas
        for codigo, nome, tipo, conciliavel in CONTAS_BR:
            conta = Conta.search(dom + [("code", "=", codigo)], limit=1)
            if not conta:
                conta = Conta.create(
                    {
                        "code": codigo,
                        "name": nome,
                        "account_type": tipo,
                        "reconcile": conciliavel,
                        "company_ids": [(6, 0, [empresa.id])],
                    }
                )
                criadas += 1
            nossas |= conta
        rel.append(
            f"Plano de contas: {criadas} contas criadas ({len(CONTAS_BR)} no plano)."
        )
        apagadas = 0
        for codigo in CONTAS_REMOVIDAS:
            conta = Conta.search(dom + [("code", "=", codigo)], limit=1)
            if conta and not self.env["account.move.line"].search_count(
                [("account_id", "=", conta.id)], limit=1
            ):
                conta.unlink()
                apagadas += 1
        if apagadas:
            rel.append(
                f"{apagadas} contas do plano anterior apagadas (sem lançamentos)."
            )

        # 2. Diários (contas bancárias, aplicações, cartões, caixa)
        Diario = (
            self.env["account.journal"]
            .with_company(empresa)
            .with_context(active_test=False)
        )
        modelo_wise = False
        if "account.statement.import.sheet.mapping" in self.env:
            modelo_wise = self.env["account.statement.import.sheet.mapping"].search(
                [("name", "ilike", "wise")], limit=1
            )
        novos = arquivados = 0
        for (
            nome,
            codigo,
            conta_cod,
            conta_nome,
            tipo,
            moeda,
            numero,
            ativa,
            pai,
            projeto,
            prefixo,
        ) in DIARIOS_BR:
            conta = Conta.search(dom + [("code", "=", conta_cod)], limit=1)
            if not conta:
                vals = {
                    "code": conta_cod,
                    "name": conta_nome or nome,
                    "reconcile": tipo == "credit",
                    "account_type": "liability_credit_card"
                    if tipo == "credit"
                    else "asset_cash",
                    "company_ids": [(6, 0, [empresa.id])],
                }
                if moeda:
                    vals["currency_id"] = self.env.ref(f"base.{moeda}").id
                conta = Conta.create(vals)
            nossas |= conta
            diario = Diario.search(
                [("company_id", "=", empresa.id), ("code", "=", codigo)], limit=1
            )
            if not diario:
                vals = {
                    "name": nome,
                    "code": codigo,
                    "type": tipo,
                    "company_id": empresa.id,
                    "default_account_id": conta.id,
                    "split_prefixo": prefixo,
                }
                if moeda:
                    vals["currency_id"] = self.env.ref(f"base.{moeda}").id
                if numero and tipo == "bank":
                    vals["bank_acc_number"] = numero
                if modelo_wise and codigo.startswith("W"):
                    vals.update(
                        split_sheet_mapping_id=modelo_wise.id,
                        split_extrato_decrescente=True,
                    )
                nota = []
                if pai and pai != numero:
                    nota.append(f"Conta principal: {pai}")
                if projeto:
                    nota.append(f"Projeto incentivado (só anotação): {projeto}")
                if nota and "split_observacao" in Diario._fields:
                    vals["split_observacao"] = " · ".join(nota)
                diario = Diario.create(vals)
                novos += 1
                if not ativa:
                    diario.active = False
                    arquivados += 1
        rel.append(
            f"Diários: {novos} criados, {arquivados} deles arquivados (encerrados)."
        )

        # 3. Diários de venda e compra: conta padrão
        for tipo, codigo in (("sale", "400100"), ("purchase", "510100")):
            conta = Conta.search(dom + [("code", "=", codigo)], limit=1)
            for d in Diario.search(
                [
                    ("company_id", "=", empresa.id),
                    ("type", "=", tipo),
                    ("active", "=", True),
                ]
            ):
                if conta and d.default_account_id != conta:
                    d.default_account_id = conta
                    rel.append(
                        f"Diário {d.name}: conta padrão agora {conta.code} {conta.name}"
                    )

        # 4. Sem imposto padrão nas compras
        if (
            "account_purchase_tax_id" in empresa._fields
            and empresa.account_purchase_tax_id
        ):
            rel.append(
                f"Imposto padrão nas compras removido "
                f"({empresa.account_purchase_tax_id.name})."
            )
            empresa.account_purchase_tax_id = False

        # 5. Diários genéricos do pacote, sem lançamentos: arquivados
        nossos = {d[1] for d in DIARIOS_BR}
        for d in Diario.search(
            [
                ("company_id", "=", empresa.id),
                ("type", "in", ("bank", "cash", "credit")),
                ("code", "not in", list(nossos)),
                ("active", "=", True),
            ]
        ):
            if not self.env["account.move"].search_count(
                [("journal_id", "=", d.id)], limit=1
            ):
                d.active = False
                rel.append(f"Diário genérico arquivado: {d.name}")

        # 6. Contas genéricas sem uso: obsoletas
        impostos = (
            self.env["account.tax"]
            .with_context(active_test=False)
            .search([("company_id", "=", empresa.id)])
        )
        em_uso = (
            nossas
            | impostos.mapped("invoice_repartition_line_ids.account_id")
            | impostos.mapped("refund_repartition_line_ids.account_id")
        )
        for campo in (
            "income_currency_exchange_account_id",
            "expense_currency_exchange_account_id",
            "account_journal_suspense_account_id",
            "transfer_account_id",
            "default_cash_difference_income_account_id",
            "default_cash_difference_expense_account_id",
            "account_journal_early_pay_discount_gain_account_id",
            "account_journal_early_pay_discount_loss_account_id",
        ):
            if campo in empresa._fields and empresa[campo]:
                em_uso |= empresa[campo]
        em_uso |= Diario.search([("company_id", "=", empresa.id)]).mapped(
            "default_account_id"
        )
        if "product.category" in self.env:
            cats = self.env["product.category"].with_company(empresa).search([])
            for campo in (
                "property_account_income_categ_id",
                "property_account_expense_categ_id",
            ):
                if campo in cats._fields:
                    em_uso |= cats.mapped(campo)
        obsoletas = 0
        for conta in Conta.search(dom + [("deprecated", "=", False)]):
            if conta in em_uso or conta.account_type in (
                "asset_receivable",
                "liability_payable",
                "equity_unaffected",
                "off_balance",
            ):
                continue
            if self.env["account.move.line"].search_count(
                [("account_id", "=", conta.id)], limit=1
            ):
                continue
            conta.deprecated = True
            obsoletas += 1
        rel.append(
            f"{obsoletas} contas genéricas do pacote marcadas como obsoletas (dá para "
            f"reativar)."
        )

        # 7. Budgets que faltam
        rel.append(self._split_budgets())

        # 7b. Modelos de extrato (CSV), transferências e mútuo
        rel.extend(extratos_e_regras_br(self.env, empresa))
        # 7c. Extratos BB em PDF/xlsx (aplicações e cartão)
        from .extrato_bb import regras_extratos_bb

        rel.extend(regras_extratos_bb(self.env, empresa))

        # 8. Crédito de PIS/COFINS: marca pela regra atual (ver módulo de contas a
        # pagar)
        self.resultado = "\n".join(rel)
        return {
            "type": "ir.actions.act_window",
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "new",
            "name": "Split BR configurada",
        }

    def _split_budgets(self):
        Analitica = (
            self.env["account.analytic.account"].sudo().with_context(active_test=False)
        )
        plano = (
            self.env["account.analytic.plan"]
            .sudo()
            .search([("name", "ilike", "budget")], limit=1)
        )
        if not plano:
            return "Atenção: plano analítico de budgets não encontrado."
        criados = preenchidos = 0
        # A planilha inicial de budgets saiu do código (o repositório é público).
        # Sem ela, os budgets vêm pela importação de budgets (planilha).
        try:
            with file_open("split_financeiro/data/budgets_base.csv", "rb") as arq:
                texto = arq.read().decode("utf-8-sig")
        except FileNotFoundError:
            return (
                "Budgets: sem planilha inicial no código; use a importação de budgets."
            )
        if True:
            for linha in csv.DictReader(io.StringIO(texto)):
                nome = (linha.get("budget") or "").strip()
                if not nome:
                    continue
                valores = {
                    campo: (linha.get(col) or "").strip()
                    for col, campo in CAMPOS_BUDGET.items()
                    if campo in Analitica._fields
                }
                valores = {k: v for k, v in valores.items() if v and v != "--"}
                budget = Analitica.search(
                    [("name", "=", nome), ("plan_id", "child_of", plano.id)], limit=1
                )
                if not budget:
                    Analitica.create(
                        dict(valores, name=nome, plan_id=plano.id, company_id=False)
                    )
                    criados += 1
                    continue
                vazios = {k: v for k, v in valores.items() if not budget[k]}
                if vazios:
                    budget.write(vazios)
                    preenchidos += 1
        return (
            f"Budgets: {criados} criados; {preenchidos} com campos vazios preenchidos."
        )
