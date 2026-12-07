# Knowledge Catalog por time/domínio

Catálogo de conhecimento corporativo que **se atualiza sozinho** a partir do Google Workspace
(Drive, Sheets, Slides, Docs e a hierarquia do Admin SDK), organiza tudo **por time e domínio** e
expõe tudo a **LLMs** por uma única rota de busca semântica, `POST /search`. A partir do prompt do usuário,
a busca identifica o domínio certo e devolve evidências **respeitando as permissões de cada pessoa**.

O modelo de dados é **Assets + Aspects**. O asset guarda só a identidade do item. Todo o resto são *aspects*
tipados, com JSON Schema, produzidos **por conector**. O **Slack** fica com a parte humana: confirmar
domínio com um clique e receber alertas.

Stack: **Python 3.12 · FastAPI · SQLAlchemy + Alembic · Postgres 16 (Cloud SQL) + pgvector · Pub/Sub · Cloud Run · Slack Bolt · Terraform**

> Status: POC funcional. São 26 testes automatizados (16 unitários e 10 de integração ponta a ponta em Postgres real), todos passando. Eles incluem a migração 0001 → 0002 com dados. Também houve uma execução completa via emulador do Pub/Sub. Os conectores reais do Google estão implementados, mas **ainda não foram exercitados contra um Workspace real**, que é o próximo passo do piloto.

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
  IDX --> PG[(Cloud SQL Postgres<br/>assets + asset_aspects + chunks<br/>pgvector + tsvector + ACL)]
  IDX -- asset.* --> T2[(Pub/Sub<br/>kc-catalog-updates)]
  T2 --> NOT[kc-api /pubsub/notify] --> SL[Slack<br/>confirmação de domínio e alertas]
  SL -- botão confirmar --> API
  LLMS[[LLMs / agentes da empresa]] -- POST /search --> API[kc-api<br/>Router → busca híbrida → aspects → cálculo]
  API --> PG
```

### Fluxo de atualização (sem intervenção humana)

| Gatilho | O que acontece |
|---|---|
| Alguém edita uma planilha | O Drive envia um push para `/webhooks/drive`. O webhook valida o token e publica `drive.changes`. O indexer lê **só o delta** (`changes.list(pageToken)`) e publica um `file.changed` por arquivo |
| `file.changed` | Baixa o conteúdo, calcula `sha256` e recalcula os **aspects**. **Se o conteúdo não mudou, não refaz embeddings de conteúdo**. Os chunks de aspect só são re-embedados se o texto renderizado do aspect mudar. Se o conteúdo mudou, há nova versão em `asset_versions` |
| Diariamente, às 05h | `directory.sync`: OUs viram times (com hierarquia), cada time ganha um domínio automaticamente, e pessoas, gestores e grupos são atualizados. Quem foi desligado é desativado |
| De hora em hora | `catalog.reconcile`: reclassifica ativos de baixa confiança (os centroides evoluem), atualiza `directory.ownership` e `kc.freshness` (que mudam sem o arquivo mudar) e emite alertas de **ativo desatualizado** e **dono desligado** |
| A cada 12h | Renova os canais push do Drive, que expiram, e força um delta como rede de segurança |

### Classificação automática de domínio

1. `source_map` (confiança 1.0): o Shared Drive ou pasta está mapeado para o time.
2. `owner_team` (0.9): o time do dono do arquivo, segundo o Directory (cobre o "Meu Drive").
3. `semantic`: similaridade com o **centroide do domínio**, que é a média dos embeddings dos ativos confiáveis. O catálogo aprende sozinho. O LLM entra só no desempate.
4. Abaixo de 0.55, o ativo fica como `pending_review` e o dono recebe **um DM no Slack com botões** para escolher o domínio. É o **único** ponto de intervenção humana, e a resposta vira `manual`, que alimenta o centroide.

### Assets + Aspects

| Tabela | Papel |
|---|---|
| `assets` | Identidade mínima: `source`, `external_id`, `kind`, `title`, `uri`, `description`, `domain_id`, `team_id`, `status`, `content_sha256` |
| `aspect_types` | Catálogo dos tipos de aspect (slug, conector, descrição, **JSON Schema**, `embed`, `heavy`), sincronizado a partir do código |
| `asset_aspects` | `(asset_id, aspect_type) → data JSONB`, validado pelo schema, com índice GIN (`jsonb_path_ops`) |
| `chunks` | Trechos de **conteúdo** (`part=content`) e de **aspects pesquisáveis** (`part=aspect`, um por aspect `embed=true`) |

Aspects por conector (`src/kc/aspects/`):

| Conector | Aspect | Conteúdo | Pesquisável |
|---|---|---|---|
| Drive | `drive.file` | mime, dono, pastas, Shared Drive, modificação, link | — |
| Drive | `drive.sharing` | visibilidade (`restricted`/`domain`/`public`), principals | sim |
| Sheets | `sheets.schema` | abas, colunas, tipos, mín/máx/média, valores categóricos | sim |
| Sheets | `sheets.data` | linhas (até 5.000 por aba), usadas pelo cálculo | não (*heavy*) |
| Slides | `slides.deck` | nº de slides, títulos, notas do apresentador | sim |
| Docs | `docs.outline` | títulos de seção, nº de seções e de palavras | sim |
| Directory | `directory.ownership` | nome/cargo do dono, time, OU, gestor, se está ativo | sim |
| Catálogo (`kc`) | `kc.classification` | método (`source_map`/`owner_team`/`semantic`/`manual`), confiança, candidatos | — |
| Catálogo (`kc`) | `kc.lineage` | arquivos referenciados (links do Drive) | — |
| Catálogo (`kc`) | `kc.freshness` | modificação na origem, idade em dias, `stale` | — |

**Novo conector = novo módulo em `kc/aspects/` + `register(...)`.** Não há migration nem coluna nova. Os aspects
pesquisáveis viram texto embedado. Por isso uma busca por "arquivos da Carla, gerente de pricing" encontra a
planilha que ela possui, mesmo sem o nome dela no conteúdo.

### `POST /search`: a API para LLMs

A API **não gera texto**. Ela devolve evidência estruturada para o LLM consumidor raciocinar e citar.
O contrato é OpenAPI (`/openapi.json`, `operation_id=search_catalog`) e vira definição de *tool* direto.

```jsonc
// request
{
  "query": "Qual a margem média dos produtos da linha Premium?",
  "user_email": "diego.alves@acme.com",          // em nome de quem: aplica a ACL
  "domains": null,                                // null = roteamento automático
  "kinds": ["sheet", "slides"],                   // opcional
  "aspect_filters": [{"aspect": "directory.ownership", "field": "team_slug", "op": "eq", "value": "pricing"}],
  "include_aspects": "default",                   // default | all | none | ["sheets.schema", ...]
  "top_k": 8, "compute": true
}
// response (resumo)
{
  "scope":    {"mode": "auto", "domains": [{"slug": "pricing", "score": 0.50}]},
  "results":  [{"asset": {"title": "Tabela de Preços 2026", "uri": "...", "domain": "pricing"},
                "matches": [{"text": "...", "source": "content | aspect:sheets.schema", "location": {"sheet": "Preços"}}],
                "aspects": {"sheets.schema": {...}, "directory.ownership": {...}, ...}}],
  "computed": [{"op": "avg", "column": "margem_pct", "filters": {"linha": "Premium"}, "value": 39.5}],
  "owners":   [{"team": "Pricing", "slack_channel": "#time-pricing", "lead": {"name": "Carla Souza"}}],
  "instructions": "Responda somente com base em results/computed, cite asset.uri ..."
}
```

- **Roteador**: `0.35·sim(centroide) + 0.65·melhor evidência acessível + bônus` (menção ao time e glossário). Seleciona um ou mais domínios. Se o domínio escolhido não tiver nada acessível, faz *fallback* global (`auto_fallback_global`).
- **Busca híbrida**: pgvector + tsvector, fundidos por RRF, sobre chunks de conteúdo **e** de aspects. Filtros de ACL, domínio, tipo e `aspect_filters` são aplicados **antes** do ranking. Os filtros são validados contra o JSON Schema do aspect (campos em *whitelist*, valores sempre como *bind*). Operadores: `exists`, `eq`, `ne`, `in`, `contains`, `gte`, `lte`.
- **`computed`**: média, soma, máximo, mínimo e contagem calculados sobre `sheets.data`, deterministicamente, sem pedir ao LLM que faça conta.
- **Rotas de apoio** (somente leitura): `GET /aspect-types` (schemas, para montar filtros), `GET /domains`, `GET /assets/{id}?aspects=sheets.data` e `GET /teams/{slug}/tree`.
- O LLM interno (`KC_AI_PROVIDER`) é usado apenas como **desempate** de classificação e roteamento. Os embeddings são plugáveis (`KC_EMBED_PROVIDER=mock|vertex`).

### Segurança

- As permissões do Drive são espelhadas em `asset_acl` (`user:`, `group:`, `domain:`, `anyone`) e **sincronizadas a cada evento**. Os grupos do usuário vêm do Directory.
- Um usuário sem permissão recebe **404**: o sistema não revela nem que o arquivo existe. Isso é verificado nos testes.
- A leitura do Workspace usa domain-wide delegation **somente leitura**. Pub/Sub → Cloud Run usa OIDC, o Slack é validado por assinatura e o webhook do Drive, por token. Os segredos ficam no Secret Manager.
- `user_email` identifica o usuário final em nome de quem o LLM pesquisa. Em produção, a rota fica atrás do IAP ou do IAM do Cloud Run: só agentes autorizados chamam, e o header do IAP, quando presente, tem precedência.

## 3. Como rodar

### Local (sem credenciais Google)

```bash
docker compose up -d --build
```

```bash
docker compose run --rm api python scripts/seed_demo_team.py
```

```bash
curl -s localhost:8080/search -H 'content-type: application/json' -d '{"query":"Qual a margem média dos produtos da linha Premium?","user_email":"diego.alves@acme.com","top_k":3}'
```

Saída real da POC (resumida):

```
scope:    auto → pricing (0.498)
computed: avg margem_pct {linha: Premium} = 39.5
results:  Tabela de Preços 2026   [sheets.schema, directory.ownership, drive.*, kc.*]
          QBR Pricing Q3 2026     [slides.deck, ...]
          Processo de aprovação de descontos [docs.outline, ...]
owners:   Pricing — Carla Souza
```

Para simular uma edição no Drive, altere um JSON em `fixtures/drive/` e republique:

```bash
docker compose run --rm api python scripts/seed_demo_team.py --only fx-pricing-tabela
```

Testes (Postgres real, migrations do zero):

```bash
docker compose run --rm api pytest -q
```

Para LLMs: `POST /search`, além de `GET /aspect-types`, `GET /domains`, `GET /assets/{id}` e `GET /teams/{slug}/tree`. Para ingestão, fora do OpenAPI: `POST /webhooks/drive`, `POST /pubsub/push`, `POST /pubsub/notify` e `POST /slack/events`. O contrato fica em `/openapi.json` e a documentação interativa, em `/docs`.

### GCP

1. `cd infra/terraform && cp terraform.tfvars.example terraform.tfvars`, depois `terraform init && terraform apply`.
2. Adicione os segredos com `gcloud secrets versions add kc-dwd-key --data-file=key.json`, e faça o mesmo para Slack e webhook.
3. No **Admin Console** → Segurança → Delegação em todo o domínio, autorize o `workspace_reader_sa_client_id` (que sai no output do Terraform) com os escopos *readonly* de `src/kc/connectors/google_auth.py`. Isso depende do admin do Workspace.
4. Execute o job `kc-migrate` (`alembic upgrade head`). No Slack, crie o app com *Interactivity Request URL* = `slack_request_url`, para os botões de confirmação.
5. Registre `POST /search` como ferramenta nos seus agentes, a partir de `/openapi.json` (`operation_id: search_catalog`), com acesso via IAM do Cloud Run ou IAP.

## 4. Onboarding de um time (piloto)

```bash
python scripts/bootstrap_team.py --team pricing --shared-drive 0ABCdEfGhIjK --slack-channel "#time-pricing"
```

O comando sincroniza o diretório, mapeia o Shared Drive para o time, abre o canal push e enfileira o backfill. **Acabou.** O time não preenche formulário nem mantém metadados.

A partir daí, qualquer LLM da empresa consulta o time via `POST /search`. No Slack, os donos só recebem um DM quando um arquivo precisa de confirmação de domínio, ou um alerta de higiene.

## 5. Viabilidade

### Custo mensal estimado

Os valores são de ordem de grandeza (US$ e preços de lista). Confirme na calculadora do GCP para a sua região.

| Item | POC (1 time) | 50 times (~200k arquivos) |
|---|---|---|
| Cloud SQL Postgres | `db-custom-1-3840`, cerca de 50 | `db-custom-2-8192` com HA, cerca de 250 a 300 |
| Cloud Run (api + indexer, scale-to-zero) | menos de 10 | 30 a 80 |
| Pub/Sub e Scheduler | cerca de 0 (free tier) | menos de 10 |
| Embeddings (Vertex) | menos de 5 | backfill único de dezenas de US$. Depois, só o que muda: **o hash evita reprocessar** |
| LLM interno (só desempate de classificação e roteamento) | cerca de 0 | menos de 10. A geração de resposta fica no LLM consumidor |
| **Total** | **cerca de US$ 60 a 70/mês** | **cerca de US$ 330 a 480/mês** |

### Por que é viável

- **Um banco só.** O Postgres atende assets, aspects (JSONB + GIN), vetores (HNSW), texto (GIN) e ACL. Não há Elasticsearch, vector DB ou grafo separados para operar.
- **Extensível sem migração.** Um conector novo declara seus aspect types com JSON Schema. O banco não muda.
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
| **Modelo de metadados** | Entries + Aspects (aspect types com schema) | **Assets + Aspects** no mesmo espírito, com aspect types por conector e JSON Schema. Isso facilita sincronizar com o catálogo do Google no futuro |
| **Foco** | Dados estruturados do GCP: BigQuery, AlloyDB, Spanner e Cloud SQL (GA); Firestore e Looker (Preview) | **Conhecimento dos times**: Sheets, Slides, Docs e hierarquia de pessoas |
| **Google Workspace (Drive/Docs/Sheets/Slides)** | Não citado como fonte no lançamento. O não-estruturado vem de Cloud Storage (Smart Storage, *Preview*) | **Nativo**, com extração por tipo (abas e colunas, slides e notas, seções) |
| **Organização por time/domínio** | Data products (GA) e glossários gerados (*Preview*), definidos por quem publica | **Automática**: OUs do Admin SDK viram times e domínios, com dono, gestor e canal |
| **Atualização** | Enriquecimento contínuo de metadados técnicos (schemas, query logs) | Push do Drive + delta + hash, **em segundos**, sem curadoria |
| **Classificação de ativos** | Por fonte/projeto e curadoria | 3 regras automáticas + centroide que aprende + confirmação em 1 clique no Slack |
| **Consumo por agentes** | Busca semântica (GA) e agentes no Gemini Enterprise (*Preview*) | `POST /search` agnóstico de LLM: roteamento por domínio, ACL do usuário final, filtros por aspect, trechos citáveis e **cálculo direto em planilha** |
| **Permissões** | Respeita permissões de metadados da origem | ACL do Drive espelhada por evento; 404 sem acesso |
| **Slack** | Não há integração | Canal humano: confirmação de domínio em 1 clique e alertas de asset desatualizado ou dono desligado |
| **LLM** | Gemini | **Qualquer um** consome `/search`; embeddings plugáveis (Vertex ou mock) |
| **Linhagem** | **Automática em BigQuery** e servidor MCP de linhagem | Por referência entre documentos (links do Drive) |
| **Profiling e qualidade de dados** | **Sim** (data quality/profiling em BigQuery) | Não (fora de escopo) |
| **Operação** | **Totalmente gerenciado, com SLA** | Você opera: Cloud Run + Cloud SQL, com IaC pronta |
| **Custo** | Por consumo (ver a página de preços do Knowledge Catalog) | Previsível: cerca de US$ 60 a 80 por mês na POC e 350 a 500 com 50 times |

### Leitura honesta

- **Onde esta arquitetura é melhor:**
  - cobre o conhecimento que vive no Workspace e que o catálogo do Google não indexa hoje;
  - se organiza sozinha pela hierarquia real da empresa;
  - escopa a busca por time, com a ACL do usuário final;
  - expõe aspects filtráveis e cálculos prontos para qualquer LLM;
  - usa o Slack só onde precisa de um humano;
  - não te prende a um LLM.
- **Onde o Google é melhor:** metadados técnicos e linhagem de BigQuery e bancos GCP, profiling e qualidade de dados, data products governados, e operação gerenciada.
- **Recomendação: complementar, não substituir.** Use o Knowledge Catalog do Google para o *data estate* estruturado e este sistema para o conhecimento dos times. O roadmap inclui ler o catálogo do Google como mais uma fonte (via Dataplex API), para o agente responder sobre os dois mundos no mesmo lugar.

Fontes: [Introducing the Google Cloud Knowledge Catalog](https://cloud.google.com/blog/products/data-analytics/introducing-the-google-cloud-knowledge-catalog) · [Knowledge Catalog release notes](https://docs.cloud.google.com/knowledge-catalog/docs/release-notes)

## 7. Roadmap

1. Piloto com 1 time real: DWD, `bootstrap_team.py`, Slack e `KC_EMBED_PROVIDER=vertex`.
2. Servidor MCP como *wrapper* fino de `POST /search` e `GET /assets/{id}`, para agentes que falam MCP.
3. Conectores para BigQuery (`INFORMATION_SCHEMA`), o próprio Knowledge Catalog do Google e canais do Slack de cada time.
4. Mais aspects: `bigquery.table`, `slack.channel`, `kc.quality` (completude, duplicidade). Cache semântico e avaliação de recuperação (recall@k por domínio).
5. PDFs e arquivos do Office no Drive (export + OCR).

## Estrutura

```
src/kc/
  config.py db.py models.py bus.py
  aspects/     registry + aspects por conector: drive, sheets, slides, docs, directory, catalog (kc.*)
  connectors/  drive, sheets, slides, docs, directory (Google) + fixtures (offline)
  pipeline/    extract, chunk, classify, aspect_store, index (handler idempotente de eventos)
  ai/          providers (embeddings mock | vertex; LLM de desempate)
  agents/      router, search_service, tools (busca híbrida + ACL + aspect filters, sheet_query, who_owns)
  api/         app.py (FastAPI) + schemas.py (contrato para LLMs)
  slack/       bot (confirmação de domínio, alertas) + blocks
  workers/     ingest_worker (pull, local)
alembic/       migrations: 0001_init, 0002_assets_aspects (migra colunas → aspects, com downgrade)
infra/terraform/  Cloud SQL, Pub/Sub + DLQ, Cloud Run, Scheduler, IAM, Secret Manager
fixtures/      time de exemplo: Pricing, Vendas, Logística
scripts/       seed_demo_team, bootstrap_team, renew_watch_channels
tests/         unitários + integração
```
