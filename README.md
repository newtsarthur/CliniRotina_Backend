# CliniRotina Backend

![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![Python](https://img.shields.io/badge/Python-3776AB?logo=python&logoColor=white)
![Supabase](https://img.shields.io/badge/Supabase-3ECF8E?logo=supabase&logoColor=white)
![Vercel](https://img.shields.io/badge/Vercel-000000?logo=vercel&logoColor=white)

> **CliniRotina** — Sistema de organização de rotinas de saúde para idosos (projeto da faculdade).  
> Backend em **FastAPI** com banco de dados **Supabase (PostgreSQL)**, deploy na **Vercel** via `@vercel/python`.

---

## 📁 Estrutura de pastas

```
CliniRotina_Backend/
├── app/
│   ├── main.py                 # App FastAPI, CORS, rotas
│   ├── dependencies.py         # Autenticação, autorização, usuário atual
│   ├── config.py               # Configurações (Settings via .env)
│   ├── routers/                # Endpoints da API
│   │   ├── auth.py             # Login / registro / me
│   │   ├── medicamento.py      # CRUD de medicamentos
│   │   ├── consultas.py        # CRUD de compromissos médicos
│   │   ├── vinculo.py          # Vínculos cuidador–idoso
│   │   ├── optimization.py     # Otimização de rotinas + benchmark
│   │   └── paralelismo.py      # Benchmarks CPU e I/O concorrente
│   ├── services/               # Lógica de negócio e clientes
│   │   ├── supabase_client.py  # Cliente Supabase singleton
│   │   ├── medicamento.py
│   │   ├── compromisso.py
│   │   ├── auth.py
│   │   ├── vinculo.py
│   │   └── optimization.py
│   └── schemas/                # Schemas Pydantic de request/response
├── requirements.txt            # Dependências Python
├── vercel.json                 # Configuração de deploy na Vercel
└── .env                        # Variáveis de ambiente (não versionado)
```

---

## 🚀 Como rodar localmente

```bash
# 1. Criar e ativar venv
python -m venv venv
source venv/bin/activate   # Linux/macOS
# venv\Scripts\activate    # Windows

# 2. Instalar dependências
pip install -r requirements.txt

# 3. Configurar variáveis de ambiente (crie um arquivo .env com as variáveis abaixo)

# 4. Subir o servidor
uvicorn app.main:app --reload
# Acesse: http://localhost:8000
# Docs:  http://localhost:8000/docs
```

---

## ⚙️ Variáveis de ambiente

| Variável | Obrigatória? | Descrição |
|----------|:------------:|-----------|
| `SUPABASE_URL` | Sim | URL do projeto Supabase |
| `SUPABASE_KEY` | Sim | Chave `anon` ou `service_role` do Supabase |
| `JWT_SECRET` | Sim | Segredo para assinar tokens JWT |
| `JWT_ALGORITHM` | Não | Algoritmo JWT (padrão: `HS256`) |
| `JWT_EXPIRE_HOURS` | Não | Expiração do access token em horas (padrão: `24`) |
| `FRONTEND_URL` | Não | Origens CORS extras (separadas por vírgula) |
| `VERCEL` | Não | Detectado automaticamente na Vercel (`"1"` ou ausente) |

> **Nunca** commite o arquivo `.env`.

---

## 📡 Resumo dos endpoints por módulo

| Módulo | Prefixo | Principais endpoints |
|--------|---------|---------------------|
| **Auth** | `/auth` | `POST /register`, `POST /login`, `GET /me` |
| **Medicamentos** | `/medicamentos` | `POST`, `GET`, `GET /{id}`, `PUT /{id}`, `DELETE /{id}` |
| **Consultas** | `/consultas` | `POST`, `GET`, `GET /{id}`, `PUT /{id}`, `DELETE /{id}` |
| **Vínculos** | `/vinculos` | `POST`, `GET`, `DELETE /{id}` |
| **Otimização** | `/optimization` | `POST /suggest`, `POST /benchmark` |
| **Paralelismo** | `/paralelismo` | `GET /benchmark-adesao`, `GET /dashboard-concorrente/{id_idoso}` |
| **Raiz/Saúde** | `/` | `GET /`, `GET /health` |

Todas as rotas (exceto `/auth/*` e `/health`) exigem **Bearer token** JWT no header `Authorization`.

---

## 🔀 Paralelismo

Este projeto implementa **dois eixos de paralelismo** como requisito acadêmico:

### 1. `GET /paralelismo/benchmark-adesao` — Benchmark CPU-bound

Compara execução **sequencial** vs **paralela** de uma carga CPU-intensiva: detecção de conflitos de horários de medicamentos (janela de 15 min, complexidade O(n²)).

**Parâmetros**
- `registros` (query, opcional): alvo de registros a processar — *default 5000, máximo 20000*

**Estratégia**
- **Sequencial**: 1 núcleo, loop único.
- **Paralelo**: divide o **loop externo (índice i)** entre *workers* usando `multiprocessing.get_context("fork")` + `Process` + `Pipe` (compatível com Vercel serverless). Cada worker compara seus índices `i` com **todos** `j > i` até o final, garantindo resultado idêntico ao sequencial.
- **Fallback**: se `fork`/`Pipe` falhar (ex.: Vercel sem `/dev/shm`), cai para `ThreadPoolExecutor` e reporta `modo_usado: "threads"` + `motivo_fallback`.
- **Determinismo**: seed fixa (`SEED_BASE = 42`); `resultados_identicos: true` é **obrigatório**.

**Resposta (JSON)**

```json
{
  "tempo_sequencial_ms": 1234.56,
  "tempo_paralelo_ms": 567.89,
  "speedup": 2.17,
  "nucleos_utilizados": 4,
  "nucleos_disponiveis": 4,
  "total_registros_processados": 5000,
  "modo_usado": "processos",
  "motivo_fallback": null,
  "ambiente": "local",
  "resultados_identicos": true
}
```

> **Legenda:** valores ilustrativos.

| Campo | Significado |
|-------|-------------|
| `tempo_sequencial_ms` | Tempo da execução baseline (1 núcleo) |
| `tempo_paralelo_ms` | Tempo da execução paralela (ou fallback) |
| `speedup` | `tempo_sequencial / tempo_paralelo` (2 casas decimais) |
| `nucleos_utilizados` | Workers efetivamente usados |
| `nucleos_disponiveis` | `len(os.sched_getaffinity(0))` (fallback `os.cpu_count()`) |
| `total_registros_processados` | Slots de medicamento efetivamente processados |
| `modo_usado` | `"processos"`, `"threads"` ou `"sequencial"` |
| `motivo_fallback` | `null` se usou processos; string com erro se caiu para threads |
| `ambiente` | `"local"` ou `"vercel"` (detectado via `os.environ.get("VERCEL")`) |
| `resultados_identicos` | **Sempre deve ser `true`** — garante correção do paralelismo |

**Por que o speedup na Vercel é menor?**  
Medições reais: no PC local (4 núcleos) speedup de **2,21x**; na Vercel (2 núcleos disponíveis) speedup de **1,19x**; em ambos os casos os resultados são idênticos ao sequencial (`resultados_identicos: true`). Ambientes serverless expõem poucos núcleos e não garantem CPU dedicada; o speedup de CPU-bound tende a ser modesto.

**Por que o resultado precisa ser idêntico?**  
O paralelismo divide o loop externo (cada worker pega um range de `i`), mas o loop interno **compara `i` com todos `j > i` até o final**. Isso cobre exatamente os mesmos pares `(i, j)` que o sequencial, só distribuído. Se `resultados_identicos` for `false`, há bug na divisão de trabalho.

---

### 2. `GET /paralelismo/dashboard-concorrente/{id_idoso}` — Consultas I/O-bound concorrentes

Busca 4 tabelas do Supabase para um idoso: **medicamento**, **horario_rotina**, **registro_adesao**, **compromisso_medico**.

- **Sequencial**: 4 queries uma após a outra (cronometrado).
- **Concorrente**: `ThreadPoolExecutor(max_workers=4)` dispara as 4 queries **simultaneamente** (concorrência de I/O).
- **Resposta**: usa os dados da execução concorrente (`dados`), reporta tempos e speedup. Erros por tabela não derrubam a rota (`erros`).

**Resposta (JSON)**

```json
{
  "dados": {
    "medicamento": [...],
    "horario_rotina": [...],
    "registro_adesao": [...],
    "compromisso_medico": [...]
  },
  "tempo_sequencial_ms": 850.12,
  "tempo_concorrente_ms": 240.55,
  "speedup": 3.53,
  "erros": {}
}
```

> **Legenda:** valores ilustrativos. A concorrência de I/O tende a trazer ganho porque o gargalo é a latência de rede; <!-- preencher com a medição na Vercel -->.

---

## 🌐 Deploy na Vercel

O projeto já está configurado para deploy via `@vercel/python`:

**`vercel.json` (real do repositório)**
```json
{
  "builds": [{ "src": "app/main.py", "use": "@vercel/python" }],
  "routes": [{ "src": "/(.*)", "dest": "app/main.py" }]
}
```

- Variáveis de ambiente devem ser definidas no painel da Vercel (Settings → Environment Variables).
- CORS no `main.py`: `allow_origins=["*"]` (desenvolvimento) + `FRONTEND_URL` opcional para origens extras.

---

## 👥 Equipe

- **Arthur Belo** — *Desenvolvedor Back-end*
- **Bruno Lourenço** — *Scrum Master*
- **Jean Ricardo** — *Desenvolvedor Front-end*
- **Thiago Vinicius** — *Banco de Dados*
- **Victor Gouveia** — *Product Owner*

---

## 📸 Capturas de tela

<!-- preencher -->
| Tela | Imagem |
|------|--------|
| Swagger UI | `![Swagger](docs/swagger.png)` |
| Benchmark resultado | `![Benchmark](docs/benchmark.png)` |

---

## 📄 Licença

Projeto acadêmico — uso educacional.