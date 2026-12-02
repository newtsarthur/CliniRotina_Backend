"""Router de paralelismo: benchmarks CPU-bound e I/O-bound concorrente."""

import os
import time
import random
import statistics
from concurrent.futures import ThreadPoolExecutor, as_completed
from multiprocessing import get_context
from typing import List, Dict, Any, Optional
from datetime import datetime, timedelta

from fastapi import APIRouter, Query, HTTPException, status, Depends
from pydantic import UUID4

from app.dependencies import get_current_user, resolver_id_idoso, garantir_acesso_idoso
from app.services.supabase_client import get_supabase
from app.services.medicamento import list_medicamentos_de
from app.services.compromisso import list_compromissos

router = APIRouter(prefix="/paralelismo", tags=["Paralelismo e Benchmarks"])


# =============================================================================
# Constantes e configuração
# =============================================================================

CONFLICT_WINDOW_MINUTES = 15
DEFAULT_REGISTROS = 5000
MAX_REGISTROS = 20000
SEED_BASE = 42


# =============================================================================
# Funções de trabalho CPU-bound (nível de módulo = picklable)
# =============================================================================

def _generate_slots_for_idoso(idoso_idx: int, num_medicamentos: int, dias: int, seed: int) -> List[Dict[str, Any]]:
    """Gera horários simulados de medicamentos para um idoso ao longo de vários dias."""
    random.seed(seed + idoso_idx * 1000)
    slots = []
    for dia in range(dias):
        base_date = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=dia)
        for med_idx in range(num_medicamentos):
            # Distribuir ao longo do dia com alguma aleatoriedade
            hora_base = (med_idx * 24) // num_medicamentos
            hora = (hora_base + random.randint(-1, 1)) % 24
            minuto = random.choice([0, 15, 30, 45])
            slots.append({
                "id_ref": f"idoso_{idoso_idx}_med_{med_idx}_dia_{dia}",
                "hora": hora,
                "minuto": minuto,
                "data": base_date.date().isoformat(),
                "fixo": False,
            })
    return slots


def _detect_conflicts(slots: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Detecta conflitos par-a-par (janela de 15 min) e calcula estatísticas."""
    n = len(slots)
    conflitos_exatos = 0
    quase_conflitos = 0

    for i in range(n):
        si = slots[i]
        ti = si["hora"] * 60 + si["minuto"]
        for j in range(i + 1, n):
            sj = slots[j]
            tj = sj["hora"] * 60 + sj["minuto"]
            diff = abs(ti - tj)
            if diff == 0:
                conflitos_exatos += 1
            elif diff < CONFLICT_WINDOW_MINUTES:
                quase_conflitos += 1

    return {
        "total_slots": n,
        "conflitos_exatos": conflitos_exatos,
        "quase_conflitos": quase_conflitos,
        "total_conflitos": conflitos_exatos + quase_conflitos,
    }


def _process_chunk_indices(args: tuple) -> Dict[str, Any]:
    """Worker function para processar um range de índices i (loop externo).

    Cada worker recebe a lista completa de slots e um range [start_i, end_i)
    para processar o loop externo, comparando cada i com todos j > i.
    """
    all_slots, start_i, end_i = args
    n = len(all_slots)
    conflitos_exatos = 0
    quase_conflitos = 0

    # Loop externo: apenas índices no range deste worker
    for i in range(start_i, min(end_i, n)):
        si = all_slots[i]
        ti = si["hora"] * 60 + si["minuto"]
        # Loop interno: todos j > i (até o final da lista)
        for j in range(i + 1, n):
            sj = all_slots[j]
            tj = sj["hora"] * 60 + sj["minuto"]
            diff = abs(ti - tj)
            if diff == 0:
                conflitos_exatos += 1
            elif diff < CONFLICT_WINDOW_MINUTES:
                quase_conflitos += 1

    return {
        "conflitos_exatos": conflitos_exatos,
        "quase_conflitos": quase_conflitos,
    }


def _run_cpu_benchmark_sequential(registros: int) -> Dict[str, Any]:
    """Executa benchmark CPU-bound de forma sequencial."""
    # Estimar número de idosos e medicamentos para atingir ~registros
    num_medicamentos = 8
    dias = 7
    slots_por_idoso = num_medicamentos * dias
    num_idosos = max(1, registros // slots_por_idoso)

    start = time.perf_counter()
    all_slots = []
    for i in range(num_idosos):
        all_slots.extend(_generate_slots_for_idoso(i, num_medicamentos, dias, SEED_BASE))
    stats = _detect_conflicts(all_slots)
    elapsed_ms = (time.perf_counter() - start) * 1000

    stats["tempo_ms"] = elapsed_ms
    stats["slots_processados"] = len(all_slots)
    return stats


def _run_cpu_benchmark_parallel(registros: int, workers: int) -> Dict[str, Any]:
    """Executa benchmark CPU-bound em paralelo usando fork + Pipe.

    Divide o loop externo (índice i) entre workers. Cada worker compara
    seus índices i com todos j > i (até o final), garantindo resultados idênticos
    ao sequencial.
    """
    num_medicamentos = 8
    dias = 7
    slots_por_idoso = num_medicamentos * dias
    num_idosos = max(1, registros // slots_por_idoso)

    # Gerar todos os slots UMA VEZ no processo principal
    all_slots = []
    for i in range(num_idosos):
        all_slots.extend(_generate_slots_for_idoso(i, num_medicamentos, dias, SEED_BASE))

    n = len(all_slots)

    # Dividir o loop externo (índices i) entre workers
    # Cada worker processa um range contíguo de i's
    chunk_size = max(1, n // workers)
    chunks = []
    for w in range(workers):
        start_i = w * chunk_size
        end_i = n if w == workers - 1 else (w + 1) * chunk_size
        if start_i < end_i:
            chunks.append((all_slots, start_i, end_i))

    ctx = get_context("fork")
    start = time.perf_counter()

    # Usar Process + Pipe (sem Pool/Queue que falham na Vercel)
    processes = []
    parent_connections = []

    for chunk_args in chunks:
        parent_conn, child_conn = ctx.Pipe()
        p = ctx.Process(target=_worker_process_indices, args=(child_conn, chunk_args))
        p.start()
        processes.append(p)
        parent_connections.append(parent_conn)
        child_conn.close()

    # Coletar resultados
    results = []
    for conn in parent_connections:
        results.append(conn.recv())
        conn.close()

    for p in processes:
        p.join()

    elapsed_ms = (time.perf_counter() - start) * 1000

    # Agregar resultados (somar conflitos de cada range de i)
    total_conflitos_exatos = sum(r["conflitos_exatos"] for r in results)
    total_quase_conflitos = sum(r["quase_conflitos"] for r in results)

    return {
        "total_slots": n,
        "conflitos_exatos": total_conflitos_exatos,
        "quase_conflitos": total_quase_conflitos,
        "total_conflitos": total_conflitos_exatos + total_quase_conflitos,
        "slots_processados": n,
        "tempo_ms": elapsed_ms,
    }


def _worker_process_indices(conn, chunk_args: tuple):
    """Worker process function - runs in child process."""
    result = _process_chunk_indices(chunk_args)
    conn.send(result)
    conn.close()


# =============================================================================
# Endpoint 1: Benchmark de adesão (CPU-bound)
# =============================================================================

@router.get("/benchmark-adesao", status_code=status.HTTP_200_OK)
async def benchmark_adesao(
    registros: int = Query(DEFAULT_REGISTROS, ge=100, le=MAX_REGISTROS, description="Número alvo de registros a processar"),
    current_user: dict = Depends(get_current_user),
):
    """Benchmark CPU-bound: detecção de conflitos de horários (O(n²)).

    Compara execução sequencial vs paralela (processos com fork+Pipe).
    Em serverless (Vercel), faz fallback automático para threads.
    """
    # Detectar ambiente
    is_vercel = os.environ.get("VERCEL") is not None
    ambiente = "vercel" if is_vercel else "local"

    # Determinar núcleos disponíveis
    try:
        nucleos_disponiveis = len(os.sched_getaffinity(0))
    except AttributeError:
        nucleos_disponiveis = os.cpu_count() or 1

    # Determinar workers (máximo 8, limitado por núcleos e registros)
    max_workers = min(8, nucleos_disponiveis, max(1, registros // 500))

    # Executar sequencial (baseline)
    seq_result = _run_cpu_benchmark_sequential(registros)
    tempo_sequencial_ms = seq_result["tempo_ms"]

    # Tentar paralelo
    modo_usado = "sequencial"
    motivo_fallback = None
    tempo_paralelo_ms = tempo_sequencial_ms
    nucleos_utilizados = 1

    if max_workers > 1:
        try:
            par_result = _run_cpu_benchmark_parallel(registros, max_workers)
            tempo_paralelo_ms = par_result["tempo_ms"]

            # Verificar resultados idênticos
            resultados_identicos = (
                seq_result["conflitos_exatos"] == par_result["conflitos_exatos"] and
                seq_result["quase_conflitos"] == par_result["quase_conflitos"] and
                seq_result["slots_processados"] == par_result["slots_processados"]
            )

            modo_usado = "processos"
            nucleos_utilizados = max_workers
        except Exception as e:
            # Fallback para ThreadPoolExecutor
            motivo_fallback = f"{type(e).__name__}: {str(e)[:200]}"

            # Fallback com threads (ainda paralelismo, mas I/O bound style)
            try:
                with ThreadPoolExecutor(max_workers=max_workers) as executor:
                    num_medicamentos = 8
                    dias = 7
                    slots_por_idoso = num_medicamentos * dias
                    num_idosos = max(1, registros // slots_por_idoso)

                    # Gerar todos os slots UMA VEZ
                    all_slots = []
                    for i in range(num_idosos):
                        all_slots.extend(_generate_slots_for_idoso(i, num_medicamentos, dias, SEED_BASE))

                    n = len(all_slots)

                    # Dividir loop externo entre threads
                    chunk_size = max(1, n // max_workers)
                    chunks = []
                    for w in range(max_workers):
                        start_i = w * chunk_size
                        end_i = n if w == max_workers - 1 else (w + 1) * chunk_size
                        if start_i < end_i:
                            chunks.append((all_slots, start_i, end_i))

                    start = time.perf_counter()
                    futures = [executor.submit(_process_chunk_indices, chunk) for chunk in chunks]
                    results = [f.result() for f in as_completed(futures)]
                    tempo_paralelo_ms = (time.perf_counter() - start) * 1000

                    total_conflitos_exatos = sum(r["conflitos_exatos"] for r in results)
                    total_quase_conflitos = sum(r["quase_conflitos"] for r in results)

                    resultados_identicos = (
                        seq_result["conflitos_exatos"] == total_conflitos_exatos and
                        seq_result["quase_conflitos"] == total_quase_conflitos and
                        seq_result["slots_processados"] == n
                    )

                    modo_usado = "threads"
                    nucleos_utilizados = max_workers
            except Exception as e2:
                # Se até threads falhar, usar sequencial
                motivo_fallback = f"{motivo_fallback}; fallback threads falhou: {type(e2).__name__}: {str(e2)[:100]}"
                tempo_paralelo_ms = tempo_sequencial_ms
                resultados_identicos = True
                nucleos_utilizados = 1
                modo_usado = "sequencial"
    else:
        # Apenas 1 núcleo disponível
        tempo_paralelo_ms = tempo_sequencial_ms
        resultados_identicos = True
        nucleos_utilizados = 1

    # Calcular speedup
    speedup = round(tempo_sequencial_ms / tempo_paralelo_ms, 2) if tempo_paralelo_ms > 0 else 1.0

    return {
        "tempo_sequencial_ms": round(tempo_sequencial_ms, 2),
        "tempo_paralelo_ms": round(tempo_paralelo_ms, 2),
        "speedup": speedup,
        "nucleos_utilizados": nucleos_utilizados,
        "nucleos_disponiveis": nucleos_disponiveis,
        "total_registros_processados": seq_result["slots_processados"],
        "modo_usado": modo_usado,
        "motivo_fallback": motivo_fallback,
        "ambiente": ambiente,
        "resultados_identicos": resultados_identicos,
    }


# =============================================================================
# Endpoint 2: Dashboard concorrente (I/O-bound)
# =============================================================================

def _fetch_medicamentos(id_idoso: str) -> Dict[str, Any]:
    """Busca medicamentos de um idoso."""
    try:
        data = list_medicamentos_de([id_idoso])
        return {"tabela": "medicamento", "dados": data, "erro": None}
    except Exception as e:
        return {"tabela": "medicamento", "dados": [], "erro": f"{type(e).__name__}: {str(e)[:200]}"}


def _fetch_horarios_rotina(id_idoso: str) -> Dict[str, Any]:
    """Busca horários de rotina via Supabase direto (tabela horario_rotina)."""
    try:
        supabase = get_supabase()
        # Buscar medicamentos primeiro para ter os IDs
        meds = list_medicamentos_de([id_idoso])
        med_ids = [m["id"] for m in meds]
        if not med_ids:
            return {"tabela": "horario_rotina", "dados": [], "erro": None}

        result = supabase.table("horario_rotina").select("*").in_("id_medicamento", med_ids).execute()
        return {"tabela": "horario_rotina", "dados": result.data or [], "erro": None}
    except Exception as e:
        return {"tabela": "horario_rotina", "dados": [], "erro": f"{type(e).__name__}: {str(e)[:200]}"}


def _fetch_registros_adesao(id_idoso: str) -> Dict[str, Any]:
    """Busca registros de adesão via Supabase direto."""
    try:
        supabase = get_supabase()
        meds = list_medicamentos_de([id_idoso])
        med_ids = [m["id"] for m in meds]
        if not med_ids:
            return {"tabela": "registro_adesao", "dados": [], "erro": None}

        # Buscar horários dos medicamentos
        horarios_result = supabase.table("horario_rotina").select("id").in_("id_medicamento", med_ids).execute()
        horario_ids = [h["id"] for h in horarios_result.data or []]
        if not horario_ids:
            return {"tabela": "registro_adesao", "dados": [], "erro": None}

        result = supabase.table("registro_adesao").select("*").in_("id_horario", horario_ids).execute()
        return {"tabela": "registro_adesao", "dados": result.data or [], "erro": None}
    except Exception as e:
        return {"tabela": "registro_adesao", "dados": [], "erro": f"{type(e).__name__}: {str(e)[:200]}"}


def _fetch_compromissos(id_idoso: str) -> Dict[str, Any]:
    """Busca compromissos médicos."""
    try:
        data = list_compromissos([id_idoso], None, None, None)
        return {"tabela": "compromisso_medico", "dados": data, "erro": None}
    except Exception as e:
        return {"tabela": "compromisso_medico", "dados": [], "erro": f"{type(e).__name__}: {str(e)[:200]}"}


async def _run_sequential(id_idoso: str) -> tuple:
    """Executa 4 queries em sequência."""
    start = time.perf_counter()
    results = [
        _fetch_medicamentos(id_idoso),
        _fetch_horarios_rotina(id_idoso),
        _fetch_registros_adesao(id_idoso),
        _fetch_compromissos(id_idoso),
    ]
    elapsed_ms = (time.perf_counter() - start) * 1000
    return results, elapsed_ms


async def _run_concurrent(id_idoso: str) -> tuple:
    """Executa 4 queries concorrentemente com ThreadPoolExecutor."""
    start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = [
            executor.submit(_fetch_medicamentos, id_idoso),
            executor.submit(_fetch_horarios_rotina, id_idoso),
            executor.submit(_fetch_registros_adesao, id_idoso),
            executor.submit(_fetch_compromissos, id_idoso),
        ]
        results = [f.result() for f in as_completed(futures)]
    elapsed_ms = (time.perf_counter() - start) * 1000
    return results, elapsed_ms


@router.get("/dashboard-concorrente/{id_idoso}", status_code=status.HTTP_200_OK)
async def dashboard_concorrente(
    id_idoso: UUID4,
    current_user: dict = Depends(get_current_user),
):
    """Dashboard com queries I/O-bound concorrentes vs sequenciais.

    Busca medicamentos, horários, adesão e compromissos:
    - Uma vez em sequência (cronometrada)
    - Uma vez simultânea com ThreadPoolExecutor(max_workers=4)
    """
    from app.dependencies import resolver_id_idoso, garantir_acesso_idoso

    target_idoso_id = resolver_id_idoso(current_user, str(id_idoso))
    garantir_acesso_idoso(current_user, target_idoso_id)

    # Executar sequencial
    seq_results, tempo_sequencial_ms = await _run_sequential(target_idoso_id)

    # Executar concorrente
    conc_results, tempo_concorrente_ms = await _run_concurrent(target_idoso_id)

    # Preparar dados combinados (usar resultado concorrente como "dados")
    dados = {}
    erros = {}
    for r in conc_results:
        tabela = r["tabela"]
        dados[tabela] = r["dados"]
        if r["erro"]:
            erros[tabela] = r["erro"]

    # Calcular speedup
    speedup = round(tempo_sequencial_ms / tempo_concorrente_ms, 2) if tempo_concorrente_ms > 0 else 1.0

    return {
        "dados": dados,
        "tempo_sequencial_ms": round(tempo_sequencial_ms, 2),
        "tempo_concorrente_ms": round(tempo_concorrente_ms, 2),
        "speedup": speedup,
        "erros": erros,
    }