# Catraca

MVP de venda de ingressos e gestão de eventos em Django e PostgreSQL. A
vitrine web e a API de parceiros usam a mesma lotação, os mesmos ingressos
e o simulador local de pagamento.

## Como rodar

Pré-requisitos: Docker/Compose e Git. No Windows, execute dentro do WSL com o
repositório no filesystem Linux. Não é preciso copiar .env nem instalar Python.

    bash bin/up
    bash bin/down
    bash bin/gates
    bash bin/gates --feature F01
    bash bin/gates --release
    bash bin/flow

bin/up constrói a imagem pinada, sobe o banco sem publicar sua porta, executa
migrations e seed uma vez e espera web/worker prontos. bin/down remove os
serviços e listeners do projeto, preservando o volume. Uma nova subida conserva
os dados e não duplica a seed. bin/gates usa projeto, porta e volume descartáveis,
executa lint, aplica migrações em PostgreSQL, verifica o schema, roda os testes
reais e os validadores documentais e limpa seus recursos em sucesso, falha ou
interrupção. `--feature F01` também valida as evidências do candidato.
`--release` exige estado, relatórios e histórico completos para release.
Execute bash bin/flow em um clone limpo da main pública com histórico Git
completo. O comando usa um projeto descartável, executa os 18 passos com
Chromium e HTTP, verifica X14–X16, e imprime o diretório das evidências.

Para worktrees paralelos, escolha projeto e porta exclusivos:

    CAT_PROJECT=catraca-f01 CAT_PORT=18083 bash bin/up
    CAT_PROJECT=catraca-f01 CAT_PORT=18083 bash bin/down

## Endereços e defaults

- WEB e API: http://127.0.0.1:8080
- Readiness: http://127.0.0.1:8080/health/ready
- Liveness: http://127.0.0.1:8080/health/live
- CAT_PROJECT=catraca-demo
- CAT_PORT=8080
- CAT_PROFILE=demo
- CAT_GATEWAY_SCALE=1
- CAT_PARTNER_KEY=local-passgate-26

CAT_PORT altera a porta. O perfil demo exige escala 1. CAT_SECRET tem um valor
padrão de desenvolvimento local. A API começa em /api/partner.

## Credenciais de seed sintéticas

| Papel         | E-mail                | Senha        |
| ------------- | --------------------- | ------------ |
| Organizador A | gestao.a@example.test | LocalA-2026! |
| Organizador B | gestao.b@example.test | LocalB-2026! |
| Participante  | pessoa@example.test   | LocalP-2026! |

X-Api-Key: local-passgate-26. Apenas demo local, nunca reutilizar em produção.
A seed roda somente em perfis demo/test, usa hash Django, é idempotente pelo
e-mail canônico e preserva contas que não pertencem a ela.

## Mapa dos artefatos

- [Proposal](proposal.md), [Design/HLD](design.md), [Matriz](requirements-matrix.md) e [Tasks](tasks.md).
- [PRD](docs/prd/PRD.md), [ADRs](docs/architecture/adrs/README.md), [interfaces](docs/interfaces/internal.md), [OpenAPI](docs/interfaces/partner.openapi.json) e [contrato web](docs/interfaces/web.md).
- [Manifesto de versões W0](docs/architecture/version-manifest.md) e [guidelines](docs/engineering-guidelines.md).
- [Gates](docs/validation/harness.md), [catálogo de testes](docs/validation/test-catalog.md), [fluxo de avaliação](docs/validation/evaluator-flow.md) e [release contract](docs/validation/release-contract.md).
- [AGENTS](AGENTS.md), [skills](.agents/skills/README.md), [workflow](docs/agents/workflow.md) e [state](state/project-state.json).

| Feature | Spec, plano, contrato e relatórios |
| --- | --- |
| F01 Fundação | [docs/features/F01-fundacao](docs/features/F01-fundacao/) |
| F02 Identidade | [docs/features/F02-identidade](docs/features/F02-identidade/) |
| F03 Eventos | [docs/features/F03-eventos](docs/features/F03-eventos/) |
| F04 Transações | [docs/features/F04-transacoes](docs/features/F04-transacoes/) |
| F05 Participante | [docs/features/F05-participante](docs/features/F05-participante/) |
| F06 Parceiros | [docs/features/F06-parceiros](docs/features/F06-parceiros/) |
| F07 Operação | [docs/features/F07-operacao](docs/features/F07-operacao/) |

## Decisões

- **Stack.** Django fornece sessões, formulários, templates e migrações em um
  monólito modular. PostgreSQL oferece transações, bloqueios por linha e
  constraints para as regras de ingressos. Docker Compose executa a aplicação,
  o banco e o worker com as mesmas dependências no desenvolvimento e na avaliação.
  [ADR-001](docs/architecture/adrs/ADR-001.md)
- **Concorrência (R07).** As compras web e API passam pelo mesmo serviço. Dentro
  da transação, o serviço bloqueia a linha do evento, reconta os ingressos
  pendentes e confirmados e só reserva se houver vaga. Edição, liquidação,
  check-in e cancelamento respeitam a mesma ordem de locks. As duas rodadas
  de 30 compras do fluxo verificam o limite com requisições reais.
  [ADR-002](docs/architecture/adrs/ADR-002.md)
- **Gateway assíncrono.** A compra grava o ingresso pendente e o job com prazo
  na mesma transação e responde sem aguardar o pagamento. Um worker separado
  consulta jobs vencidos no PostgreSQL e revalida o estado sob o lock do evento
  antes de aplicar o resultado. A fila persiste após reinícios, e uma resposta
  tardia preserva os estados terminais.
  [ADR-003](docs/architecture/adrs/ADR-003.md)
- **Avaliação independente.** Cada avaliador recebeu o contrato e um SHA fixo
  em uma sessão nova e um clone limpo. Executou os testes em um ambiente
  isolado e registrou o veredito por item. O coordenador registrou os relatórios
  no Git e atualizou o estado. A avaliação integrada de F06 e F07 teve novas sessões.
  [Protocolo e evidências](docs/agents/workflow.md)

## Uso do produto

- Participantes consultam eventos publicados na vitrine, criam conta, compram
  e acompanham o pagamento em **Meus ingressos**.
- Organizadores criam, editam e publicam seus eventos em **Meus eventos**.
  Abra /gestao/eventos/ após entrar como organizador. A gestão do evento reúne
  lotação, receita, check-in e cancelamento.
- Parceiros consultam eventos, solicitam compras e acompanham ingressos pelas
  rotas do [OpenAPI](docs/interfaces/partner.openapi.json).
- Cartões sintéticos com finais 0001 e 0002 liquidam rápido, respectivamente
  com confirmação e recusa. Os finais 0003 e 0004 simulam os mesmos resultados
  com atraso. Use os números completos do [fluxo de avaliação](docs/validation/evaluator-flow.md).

## Pull requests

| Feature | PR |
| --- | --- |
| F01 Fundação | [#1](https://github.com/Esphios/mba-desafio-catraca/pull/1) |
| F02 Identidade | [#2](https://github.com/Esphios/mba-desafio-catraca/pull/2) |
| F03 Eventos | [#3](https://github.com/Esphios/mba-desafio-catraca/pull/3) |
| F04 Transações | [#4](https://github.com/Esphios/mba-desafio-catraca/pull/4) |
| F05 Participante | [#5](https://github.com/Esphios/mba-desafio-catraca/pull/5) |
| F06 Parceiros | [#6](https://github.com/Esphios/mba-desafio-catraca/pull/6) |
| F07 Operação | [#7](https://github.com/Esphios/mba-desafio-catraca/pull/7) |

A W5 teve desenvolvimento simultâneo em três worktrees com projetos Compose
e portas separados. Estes intervalos usam a data de commit em UTC do primeiro
e do último commit material de implementação ou testes de cada feature.

| Feature | Primeiro commit material | Último commit material |
| --- | --- | --- |
| F05 | aad4f4c · 2026-11-29 02:39:58 UTC | d81c4db · 2026-11-29 22:27:48 UTC |
| F06 | 2cbfbc6 · 2026-11-29 02:41:28 UTC | 2c6bced · 2026-11-29 13:00:57 UTC |
| F07 | 2dce636 · 2026-11-29 02:39:03 UTC | 228c105 · 2026-11-29 22:24:54 UTC |

[Relatório de release e evidências](docs/validation/releases/report.md)
