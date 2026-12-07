# Knowledge Catalog por time/domínio

Catálogo de conhecimento corporativo que **se atualiza sozinho** a partir do Google Workspace
(Drive, Sheets, Slides, Docs e a hierarquia do Admin SDK), organiza tudo **por time e domínio** e
serve de base para **agentes de IA** que, a partir do prompt do usuário, identificam o domínio certo
e respondem **respeitando as permissões de cada pessoa**. A interface principal é o **Slack**.

Stack: **Python 3.12 · FastAPI · SQLAlchemy + Alembic · Postgres 16 (Cloud SQL) + pgvector · Pub/Sub · Cloud Run · Slack Bolt · Terraform**

> Status: POC funcional. São 20 testes automatizados (12 unitários e 8 de integração ponta a ponta em Postgres real), todos passando, mais uma execução completa via emulador do Pub/Sub. Os conectores reais do Google estão implementados, mas **ainda não foram exercitados contra um Workspace real**, que é o próximo passo do piloto.

---

## 1. Problema

- O conhecimento de cada time está espalhado em planilhas, decks e docs do Drive. Ninguém sabe o que existe, quem é o dono nem se ainda está válido.
- Catálogos tradicionais dependem de curadoria manual e ficam desatualizados em semanas.
- Agentes de IA sem escopo misturam domínios, alucinam e ignoram permissões.

**Meta:** zero cadastro manual. Um time entra no catálogo com **um comando** e, a partir daí, toda edição no Drive chega ao catálogo em segundos.

## 2. Arquitetura

```mermaid
flowchart LR
  subgraph Workspace[Google Workspace]
    D[Drive / Sheets / Slides / Docs]
    A[Admin SDK<br/>OUs, pessoas, gestores, grupos]
  end
  D -- push changes.watch --> GW[Cloud Run kc-api<br/>/webhooks/drive]
  GW -- drive.changes --> T1[(Pub/Sub<br/>kc-change-events)]
  SCH[Cloud Scheduler] -- directory.sync / catalog.reconcile --> T1
  T1 -- push OIDC --> IDX[Cloud Run kc-indexer<br/>extract → chunk → classify → embed]
  T1 -. falhas .-> DLQ[(kc-dead-letter)]
  A --> IDX
  IDX --> PG[(Cloud SQL Postgres<br/>pgvector + tsvector + ACL + linhagem)]
  IDX -- asset.* --> T2[(Pub/Sub<br/>kc-catalog-updates)]
  T2 --> NOT[kc-api /pubsub/notify] --> SL[Slack]
  SL -- /catalog, @menção, botões --> API[kc-api<br/>Router → Agente de domínio]
  API --> PG
  API --> LLM[[LLM plugável<br/>Vertex Gemini / Claude / mock]]
```

### Fluxo de atualização (sem intervenção humana)

| Gatilho | O que acontece |
|---|---|
| Alguém edita uma planilha | O Drive envia um push para `/webhooks/drive`. O webhook valida o token e publica `drive.changes`. O indexer lê **só o delta** (`changes.list(pageToken)`) e publica um `file.changed` por arquivo |
| `file.changed` | Baixa o conteúdo e calcula `sha256`. **Se nada mudou, não refaz embeddings**: só sincroniza ACL e classificação. Se mudou, extrai, quebra em chunks, gera embeddings e faz upsert, com uma nova versão em `asset_versions` |
| Diariamente, às 05h | `directory.sync`: OUs viram times (com hierarquia), cada time ganha um domínio automaticamente, e pessoas, gestores e grupos são atualizados. Quem foi desligado é desativado |
| De hora em hora | `catalog.reconcile`: reclassifica ativos de baixa confiança (os centroides dos domínios evoluem) e emite alertas de **ativo desatualizado** e **dono desligado** |
| A cada 12h | Renova os canais push do Drive, que expiram, e força um delta como rede de segurança |

### Classificação automática de domínio

1. `source_map` (confiança 1.0): o Shared Drive ou pasta está mapeado para o time.
2. `owner_team` (0.9): o time do dono do arquivo, segundo o Directory (cobre o "Meu Drive").
3. `semantic`: similaridade com o **centroide do domínio**, que é a média dos embeddings dos ativos confiáveis. O catálogo aprende sozinho. O LLM entra só no desempate.
4. Abaixo de 0.55, o ativo fica como `pending_review` e o dono recebe **um DM no Slack com botões** para escolher o domínio. É o **único** ponto de intervenção humana, e a resposta vira `manual`, que alimenta o centroide.

### Agentes

- **Router**: `0.35·sim(centroide) + 0.65·melhor evidência acessível + bônus` (menção ao time e palavras do glossário). Pode selecionar vários domínios quando a pergunta é transversal.
- **Agente de domínio**: faz busca híbrida (pgvector + tsvector, fundidos por RRF) **filtrada pela ACL** de quem pergunta.
  - `sheet_query` calcula média, soma, máximo, mínimo e contagem **direto nos dados da planilha**, sem pedir ao LLM que faça conta.
  - `who_owns` e `team_tree` dizem quem é o time responsável e onde ele está na hierarquia.
  - A resposta sai com citações `[n]` e links do Drive.
- **LLM plugável** (`KC_AI_PROVIDER=mock|vertex|anthropic`, `KC_EMBED_PROVIDER=mock|vertex`). O mock é determinístico e offline e deixa a POC rodar sem custo.

### Segurança

- As permissões do Drive são espelhadas em `asset_acl` (`user:`, `group:`, `domain:`, `anyone`) e **sincronizadas a cada evento**. Os grupos do usuário vêm do Directory.
- Um usuário sem permissão recebe **404**: o sistema não revela nem que o arquivo existe. Isso é verificado nos testes.
- A leitura do Workspace usa domain-wide delegation **somente leitura**. Pub/Sub → Cloud Run usa OIDC, o Slack é validado por assinatura e o webhook do Drive, por token. Os segredos ficam no Secret Manager.
- Na POC a identidade vai no campo `user_email`. Em produção ela vem do header do IAP ou do e-mail do usuário no Slack (`users.info`).

## 3. Como rodar

### Local (sem credenciais Google)

```bash
docker compose up -d --build
```

```bash
docker compose run --rm api python scripts/seed_demo_team.py
```

```bash
curl -s localhost:8080/ask -H 'content-type: application/json' -d '{"question":"Qual a margem média dos produtos da linha Premium?","user_email":"diego.alves@acme.com"}'
```

Saída real da POC:

```
domínio: pricing
Resultado calculado na planilha: média de margem_pct para linha = Premium: **39.5** — 4 linha(s) da aba 'Preços' de 'Tabela de Preços 2026'.
[1] Tabela de Preços 2026 … [2] QBR Pricing Q3 2026 … [3] Processo de aprovação de descontos …
Responsável pelo domínio: time Pricing (#time-pricing), liderado por Carla Souza.
```

Para simular uma edição no Drive, altere um JSON em `fixtures/drive/` e republique:

```bash
docker compose run --rm api python scripts/seed_demo_team.py --only fx-pricing-tabela
```

Testes (Postgres real, migrations do zero):

```bash
docker compose run --rm api pytest -q
```

Endpoints: `POST /ask`, `GET /search`, `GET /domains`, `GET /teams/{slug}/tree`, `GET /assets/{id}`, `POST /webhooks/drive`, `POST /pubsub/push`, `POST /pubsub/notify`, `POST /slack/events`. A documentação interativa fica em `/docs`.

### GCP

1. `cd infra/terraform && cp terraform.tfvars.example terraform.tfvars`, depois `terraform init && terraform apply`.
2. Adicione os segredos com `gcloud secrets versions add kc-dwd-key --data-file=key.json`, e faça o mesmo para Slack e webhook.
3. No **Admin Console** → Segurança → Delegação em todo o domínio, autorize o `workspace_reader_sa_client_id` (que sai no output do Terraform) com os escopos *readonly* de `src/kc/connectors/google_auth.py`. Isso depende do admin do Workspace.
4. Execute o job `kc-migrate`. No Slack, crie o app com o Request URL `slack_request_url` e o comando `/catalog`.

## 4. Onboarding de um time (piloto)

```bash
python scripts/bootstrap_team.py --team pricing --shared-drive 0ABCdEfGhIjK --slack-channel "#time-pricing"
```

O comando sincroniza o diretório, mapeia o Shared Drive para o time, abre o canal push e enfileira o backfill. **Acabou.** O time não preenche formulário nem mantém metadados.

No Slack: `/catalog qual a margem média da linha Premium?` ou `/catalog dominio:logistica qual o OTIF no Norte?`.

## 5. Viabilidade

### Custo mensal estimado

Os valores são de ordem de grandeza (US$ e preços de lista). Confirme na calculadora do GCP para a sua região.

| Item | POC (1 time) | 50 times (~200k arquivos) |
|---|---|---|
| Cloud SQL Postgres | `db-custom-1-3840`, cerca de 50 | `db-custom-2-8192` com HA, cerca de 250 a 300 |
| Cloud Run (api + indexer, scale-to-zero) | menos de 10 | 30 a 80 |
| Pub/Sub e Scheduler | cerca de 0 (free tier) | menos de 10 |
| Embeddings (Vertex) | menos de 5 | backfill único de dezenas de US$. Depois, só o que muda: **o hash evita reprocessar** |
| LLM nas respostas (Gemini Flash ou Claude) | menos de 10 | proporcional ao uso, com contexto curto (≤5 trechos) |
| **Total** | **cerca de US$ 60 a 80/mês** | **cerca de US$ 350 a 500/mês** |

### Por que é viável

- **Um banco só.** O Postgres atende metadados, vetores (HNSW), texto (GIN) e ACL. Não há Elasticsearch, vector DB ou grafo separados para operar.
- **Escala horizontal barata.** O indexer é stateless e o Pub/Sub absorve picos de backfill. A DLQ isola arquivos problemáticos, e a idempotência por `event_id` e `sha256` torna seguras as reentregas *at-least-once*.
- **Latência.** Uma edição no Drive aparece no catálogo em cerca de 10 a 60 s (push do Drive + Pub/Sub + indexação), sem polling.

### Riscos e mitigação

| Risco | Mitigação |
|---|---|
| Domain-wide delegation exige aprovação do admin do Workspace | Usar escopos somente leitura e uma SA dedicada. Item 1 do piloto |
| Canais push do Drive expiram | Job de renovação a cada 12h + delta forçado (rede de segurança) |
| Quotas das APIs Drive, Sheets e Docs | Ler só o delta; o hash evita releitura de embeddings; o Pub/Sub controla a vazão (`max_instances`) |
| Planilhas muito grandes | Limite de 5.000 linhas por aba (schema + amostra). Planilhas maiores vão para o BigQuery (roadmap) |
| Filtro de ACL junto com HNSW em escala | pgvector ≥ 0.8 tem *iterative index scan*. Se preciso, dá para particionar por domínio |
| Mock de embeddings não é semântico de verdade | Ele serve para validar o pipeline. Em produção, usar `KC_EMBED_PROVIDER=vertex`. É troca de configuração |

## 6. Comparação com o Knowledge Catalog do Google

Em abril de 2026 o Google renomeou o Dataplex (Universal Catalog) para **Knowledge Catalog** e o posicionou como "motor de contexto" para agentes. A tabela abaixo usa o post de lançamento e as release notes. Itens em *Preview* no Google estão marcados.

| Critério | Google Knowledge Catalog | Esta POC |
|---|---|---|
| **Foco** | Dados estruturados do GCP: BigQuery, AlloyDB, Spanner e Cloud SQL (GA); Firestore e Looker (Preview) | **Conhecimento dos times**: Sheets, Slides, Docs e hierarquia de pessoas |
| **Google Workspace (Drive/Docs/Sheets/Slides)** | Não citado como fonte no lançamento. O não-estruturado vem de Cloud Storage (Smart Storage, *Preview*) | **Nativo**, com extração por tipo (abas e colunas, slides e notas, seções) |
| **Organização por time/domínio** | Data products (GA) e glossários gerados (*Preview*), definidos por quem publica | **Automática**: OUs do Admin SDK viram times e domínios, com dono, gestor e canal |
| **Atualização** | Enriquecimento contínuo de metadados técnicos (schemas, query logs) | Push do Drive + delta + hash, **em segundos**, sem curadoria |
| **Classificação de ativos** | Por fonte/projeto e curadoria | 3 regras automáticas + centroide que aprende + confirmação em 1 clique no Slack |
| **Agentes por domínio** | Busca semântica (GA) e agentes no Gemini Enterprise (*Preview*) | Router de domínio + agente com ACL, citações e **cálculo direto em planilha** |
| **Permissões** | Respeita permissões de metadados da origem | ACL do Drive espelhada por evento; 404 sem acesso |
| **Slack** | Não há integração | **Interface principal**: `/catalog`, menções, revisão e alertas de higiene |
| **LLM** | Gemini | **Plugável**: Gemini, Claude ou mock |
| **Linhagem** | **Automática em BigQuery** e servidor MCP de linhagem | Por referência entre documentos (links do Drive) |
| **Profiling e qualidade de dados** | **Sim** (data quality/profiling em BigQuery) | Não (fora de escopo) |
| **Operação** | **Totalmente gerenciado, com SLA** | Você opera: Cloud Run + Cloud SQL, com IaC pronta |
| **Custo** | Por consumo (ver a página de preços do Knowledge Catalog) | Previsível: cerca de US$ 60 a 80 por mês na POC e 350 a 500 com 50 times |

### Leitura honesta

- **Onde esta arquitetura é melhor:**
  - cobre o conhecimento que vive no Workspace e que o catálogo do Google não indexa hoje;
  - se organiza sozinha pela hierarquia real da empresa;
  - escopa agentes por time com ACL;
  - vive no Slack, onde a empresa já conversa;
  - não te prende a um LLM.
- **Onde o Google é melhor:** metadados técnicos e linhagem de BigQuery e bancos GCP, profiling e qualidade de dados, data products governados, e operação gerenciada.
- **Recomendação: complementar, não substituir.** Use o Knowledge Catalog do Google para o *data estate* estruturado e este sistema para o conhecimento dos times. O roadmap inclui ler o catálogo do Google como mais uma fonte (via Dataplex API), para o agente responder sobre os dois mundos no mesmo lugar.

Fontes: [Introducing the Google Cloud Knowledge Catalog](https://cloud.google.com/blog/products/data-analytics/introducing-the-google-cloud-knowledge-catalog) · [Knowledge Catalog release notes](https://docs.cloud.google.com/knowledge-catalog/docs/release-notes)

## 7. Roadmap

1. Piloto com 1 time real: DWD, `bootstrap_team.py`, Slack e `KC_EMBED_PROVIDER=vertex`.
2. Servidor MCP expondo `search`, `ask`, `sheet_query` e `team_tree` a qualquer agente da empresa.
3. Conectores para BigQuery (`INFORMATION_SCHEMA`), o próprio Knowledge Catalog do Google e canais do Slack de cada time.
4. Loop de *tool calling* nativo do LLM (hoje as ferramentas são acionadas de forma determinística), cache semântico e avaliação de respostas.
5. PDFs e arquivos do Office no Drive (export + OCR).

## Estrutura

```
src/kc/
  config.py db.py models.py bus.py
  connectors/  drive, sheets, slides, docs, directory (Google) + fixtures (offline)
  pipeline/    extract, chunk, classify, index (handler idempotente de eventos)
  ai/          providers (mock | vertex | anthropic)
  agents/      router, domain_agent, tools (busca híbrida + ACL, sheet_query, who_owns)
  api/app.py   FastAPI
  slack/       bot (Bolt) + blocks
  workers/     ingest_worker (pull, local)
alembic/       migrations (0001_init)
infra/terraform/  Cloud SQL, Pub/Sub + DLQ, Cloud Run, Scheduler, IAM, Secret Manager
fixtures/      time de exemplo: Pricing, Vendas, Logística
scripts/       seed_demo_team, bootstrap_team, renew_watch_channels
tests/         unitários + integração
```
