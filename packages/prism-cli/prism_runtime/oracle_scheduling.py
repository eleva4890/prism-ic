"""Dispatch an admitted Work frontier or a deterministic wave."""
from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from typing import Any

from prism_core.chip_dag import parallel_work_waves
from prism_core.graph_compiler import admit_frontier_ready, complete_frontier_work, frontier_is_settled, init_frontier_state
from .oracle_receipts import DagRunState, record_work_receipt_or_failure


def _run_frontier_scheduler(ctx: DagRunState, *, max_workers: int, evi_by_work: dict[str, int]) -> None:
    f_state = init_frontier_state(ctx.compiled_graph)
    admitted_at: dict[str, int] = {}
    recorded_inputs: dict[str, dict[str, Any]] = {}
    in_flight: dict[Future[dict[str, Any]], str] = {}

    with ThreadPoolExecutor(max_workers=int(max_workers)) as pool:
        while not frontier_is_settled(f_state):
            cur_dag = ctx.eval_dag()
            step = admit_frontier_ready(ctx.compiled_graph, f_state, cur_dag, max_workers=int(max_workers), evi_by_work=evi_by_work)
            now_ms = ctx.elapsed_ms()
            for ec_wid in step['early_cutoff']:
                ctx.reused_set.add(ec_wid)
                ctx.trace(ec_wid, 'early_cutoff', now_ms, now_ms, emitter=ctx.emitter)
            for q_wid in step['quarantined']:
                q_roots = list(f_state['quarantined'].get(q_wid, []))
                ctx.quarantined_works[q_wid] = q_roots
                ctx.trace(q_wid, 'quarantined', now_ms, now_ms, quarantined_by=q_roots, emitter=ctx.emitter)
            for disp_wid in step['dispatch']:
                if not ctx.accountant.try_admit(disp_wid, is_work=True):
                    f_state['running'].discard(disp_wid)
                    ctx.mark_budget_stopped(disp_wid)
                    continue
                disp_ms = ctx.elapsed_ms()
                admitted_at[disp_wid] = disp_ms
                recorded_inputs[disp_wid] = dict(cur_dag['nodes'][disp_wid]['inputs'])
                if ctx.emitter is not None:
                    ctx.emitter.mark_work_running(disp_wid, elapsed_ms=disp_ms)
                in_flight[pool.submit(ctx.worker, disp_wid)] = disp_wid

            if ctx.accountant.budget_stopped:
                for rem_wid in sorted(list(f_state['pending']), key=ctx.work_ids.index):
                    f_state['pending'].remove(rem_wid)
                    ctx.mark_budget_stopped(rem_wid)
            if not in_flight:
                for rem_wid in list(f_state['pending']):
                    f_state['pending'].remove(rem_wid)
                break

            done_futs, _ = wait(set(in_flight.keys()), return_when=FIRST_COMPLETED)
            done_pairs = sorted(((in_flight.pop(f), f) for f in done_futs), key=lambda pair: ctx.work_ids.index(pair[0]))
            for done_wid, fut in done_pairs:
                res = fut.result()
                if res.get('__budget_stopped__'):
                    f_state['running'].discard(done_wid)
                    ctx.mark_budget_stopped(done_wid)
                    continue
                done_ms = ctx.elapsed_ms()
                start_ms = admitted_at.get(done_wid, done_ms)
                ctx.work_results[done_wid] = res
                passed = record_work_receipt_or_failure(
                    work_id=done_wid, res=res, plan=ctx.plan, budget=ctx.budget, oracle_sha=ctx.oracle_sha,
                    design_sha=ctx.design_digests[done_wid], recorded_inputs=recorded_inputs[done_wid],
                    active_receipts=ctx.active_receipts, failed_works=ctx.failed_works,
                )
                q_now = complete_frontier_work(ctx.compiled_graph, f_state, done_wid, passed=passed)
                ctx.trace(
                    done_wid, 'executed_pass' if passed else 'executed_fail', start_ms, done_ms,
                    emitter=ctx.emitter, reasons=None if passed else list(res['gate']['reasons']),
                )
                for q_wid in q_now:
                    q_roots = list(f_state['quarantined'].get(q_wid, [done_wid]))
                    ctx.quarantined_works[q_wid] = q_roots
                    ctx.trace(q_wid, 'quarantined', done_ms, done_ms, quarantined_by=q_roots, emitter=ctx.emitter)

def _run_wave_scheduler(ctx: DagRunState, *, max_workers: int) -> None:
    for wave in parallel_work_waves(ctx.nodes):
        cur_dag = ctx.eval_dag()
        to_run: list[str] = []
        now_ms = ctx.elapsed_ms()
        for wid in wave:
            nxt = cur_dag['nodes'][wid]['next']
            if nxt == 'keep':
                ctx.reused_set.add(wid)
                ctx.trace(wid, 'early_cutoff', now_ms, now_ms, emitter=ctx.emitter)
            elif nxt in ('verify', 'reverify'):
                to_run.append(wid)
        if not to_run:
            continue

        wave_start_ms = ctx.elapsed_ms()
        wave_out_by_wid: dict[str, tuple[dict[str, Any], int]] = {}
        pending_wave = list(to_run)
        in_flight_wave: dict[Future[dict[str, Any]], str] = {}
        eff_max_w = min(int(max_workers), len(to_run))
        with ThreadPoolExecutor(max_workers=eff_max_w) as pool:
            while pending_wave or in_flight_wave:
                while pending_wave and len(in_flight_wave) < eff_max_w:
                    wid = pending_wave.pop(0)
                    if not ctx.accountant.try_admit(wid, is_work=True):
                        ctx.mark_budget_stopped(wid)
                        for rem_wid in pending_wave:
                            ctx.mark_budget_stopped(rem_wid)
                        pending_wave.clear()
                        break
                    if ctx.emitter is not None:
                        ctx.emitter.mark_work_running(wid, elapsed_ms=wave_start_ms)
                    in_flight_wave[pool.submit(ctx.worker, wid)] = wid
                if not in_flight_wave:
                    break
                done_futs, _ = wait(set(in_flight_wave.keys()), return_when=FIRST_COMPLETED)
                for fut in done_futs:
                    done_wid = in_flight_wave.pop(fut)
                    res = fut.result()
                    if res.get('__budget_stopped__'):
                        ctx.mark_budget_stopped(done_wid)
                        continue
                    wave_out_by_wid[done_wid] = (res, ctx.elapsed_ms())

        for wid in to_run:
            if wid not in wave_out_by_wid:
                continue
            res, done_ms = wave_out_by_wid[wid]
            ctx.work_results[wid] = res
            passed = record_work_receipt_or_failure(
                work_id=wid, res=res, plan=ctx.plan, budget=ctx.budget, oracle_sha=ctx.oracle_sha,
                design_sha=ctx.design_digests[wid], recorded_inputs=cur_dag['nodes'][wid]['inputs'],
                active_receipts=ctx.active_receipts, failed_works=ctx.failed_works,
            )
            ctx.trace(
                wid, 'executed_pass' if passed else 'executed_fail', wave_start_ms, done_ms,
                emitter=ctx.emitter, reasons=None if passed else list(res['gate']['reasons']),
            )
