# Validação de release do Catraca

O fluxo público passou em um clone limpo e completo da main em
2026-11-30T03:36:20Z, no SHA 6603c827afcc3628693330eb915606667af8c9b1. A execução usou PostgreSQL, Chromium,
HTTP e o simulador padrão com escala 1. [Saída dos 18 passos](6603c82-public/flow.log) ·
[Proveniência](6603c82-public/provenance.txt) · [Hashes dos artefatos](6603c82-public/SHA256SUMS)

## Critérios P01–P06

| Critério | Resultado | Evidência |
| --- | --- | --- |
| P01 | PASS | O gate validou o PRD, as sete features, DAG, waves e rastreabilidade dos requisitos. [Gate de release](6603c82-public/17-release-gates.log) |
| P02 | PASS | O gate confirmou FDD, plano, contrato e mapeamento de 37 critérios locais, 16 entre features e 6 de processo. [Gate de release](6603c82-public/17-release-gates.log) |
| P03 | PASS | O gate verificou metadados, hashes, vereditos e histórico dos relatórios independentes. As avaliações integradas de F06 e F07 aprovaram todos os itens. [Gate de release](6603c82-public/17-release-gates.log) |
| P04 | PASS | Estado final com sete features concluídas, SHA de implementação ancestral do merge, último relatório aprovado e PR por feature. [Estado](../../../state/project-state.json) |
| P05 | PASS | Os três PRs W5 foram mergeados com preservação do histórico e sobreposição estrita par a par. [Histórico obtido do GitHub](6603c82-public/github-history.json) |
| P06 | PASS | Clone público completo, fluxo 1–18, X14–X16, parada de containers e porta, nova subida e login nas três seeds. [Saída do fluxo](6603c82-public/flow.log) |

## Produto integrado

- O painel preservou R$ 350,00 em receita histórica após a mudança de preço.
  [Painel no Chromium](6603c82-public/browser/09-panel.png)
- Duas rajadas de 30 compras aceitaram 5 e recusaram 25 cada. O painel confirmou
  as compras em 3,77 s e 3,60 s.
- X14 registrou check-in e estorno de compra web. X15 preservou a consulta do
  ingresso parceiro após check-in e estorno, e bloqueou uma compra posterior.
- X16 observou HTTP 409 na web e HTTP 202 na API
  pela última vaga. O ingresso da web ficou consultável pela API e o ingresso
  parceiro com o mesmo e-mail ficou fora da conta web.
  [Observações de 2–16 e X14–X16](6603c82-public/browser/observations.json)
- O coordenador repetiu A28 no SHA integrado 14f5226346e323c658c815314856f23cb378d952
  com os defaults da aplicação antes de X14 e X15. O Chromium confirmou a gestão
  para o dono e a ausência dos dados para as outras sessões.
  [Verificação A28](14f5226-preliminary/a28/chromium.log) ·
  [Fluxo preliminar 1–17](14f5226-preliminary/flow/)

## Avaliações independentes

| Feature | Fase mais recente | SHA avaliado e relatório | Merge |
| --- | --- | --- | --- |
| F01 | local | [0dc9b0b](https://github.com/Esphios/mba-desafio-catraca/blob/6603c827afcc3628693330eb915606667af8c9b1/docs/features/F01-fundacao/reports/20261128T130247Z-0dc9b0b-local.md) | [PR](https://github.com/Esphios/mba-desafio-catraca/pull/1) |
| F02 | local | [8048f23](https://github.com/Esphios/mba-desafio-catraca/blob/6603c827afcc3628693330eb915606667af8c9b1/docs/features/F02-identidade/reports/20261128T133708Z-8048f23-local.md) | [PR](https://github.com/Esphios/mba-desafio-catraca/pull/2) |
| F03 | local | [7c63e4e](https://github.com/Esphios/mba-desafio-catraca/blob/6603c827afcc3628693330eb915606667af8c9b1/docs/features/F03-eventos/reports/20261128T154823Z-7c63e4e-local.md) | [PR](https://github.com/Esphios/mba-desafio-catraca/pull/3) |
| F04 | local | [421626f](https://github.com/Esphios/mba-desafio-catraca/blob/6603c827afcc3628693330eb915606667af8c9b1/docs/features/F04-transacoes/reports/20261129T022747Z-421626f-local.md) | [PR](https://github.com/Esphios/mba-desafio-catraca/pull/4) |
| F05 | local | [d81c4db](https://github.com/Esphios/mba-desafio-catraca/blob/6603c827afcc3628693330eb915606667af8c9b1/docs/features/F05-participante/reports/20261129T222943Z-d81c4db-local.md) | [PR](https://github.com/Esphios/mba-desafio-catraca/pull/5) |
| F06 | integrated | [14f5226](https://github.com/Esphios/mba-desafio-catraca/blob/6603c827afcc3628693330eb915606667af8c9b1/docs/features/F06-parceiros/reports/20261130T033502Z-14f5226-integrated.md) | [PR](https://github.com/Esphios/mba-desafio-catraca/pull/6) |
| F07 | integrated | [14f5226](https://github.com/Esphios/mba-desafio-catraca/blob/6603c827afcc3628693330eb915606667af8c9b1/docs/features/F07-operacao/reports/20261130T033426Z-14f5226-integrated.md) | [PR](https://github.com/Esphios/mba-desafio-catraca/pull/7) |

O smoke de arquitetura executado neste ambiente cobriu linux/amd64.
O smoke opcional ARM64 ficou pendente no daemon local.

A primeira repetição do gate após a publicação deste relatório falhou
na checagem de links do teste de baseline em ef1af60. Os links para as
avaliações agora apontam ao SHA público que contém os relatórios.
