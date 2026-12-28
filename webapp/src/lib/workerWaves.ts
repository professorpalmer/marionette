import type { Job } from './api';
import { isWaveCoordinator } from './jobClassification';
import { localKey, nativeActiveStatuses } from './localJobMetadata';

/** The workers of one `run_parallel` call: one row in the tracker, the workers inside. */
export type WorkerWave = { key: string; title: string; wave?: Job; workers: Job[]; active: boolean };

/** The waves of `jobs` with two workers or more. `rows` are all native rows, the wave rows included. */
export function workerWaves(jobs: Job[], rows: Job[]): WorkerWave[] {
  const parents = new Map(rows.filter(isWaveCoordinator).map(row => [row.metadata_key ?? '', row]));
  const waves = new Map<string, WorkerWave>();
  for (const job of jobs) {
    if (!job.parent_ref?.job_id.startsWith('local-wave-')) continue;
    const key = localKey(job.parent_ref);
    const wave = waves.get(key) ?? { key, title: '', wave: parents.get(key), workers: [], active: false };
    wave.workers.push(job);
    wave.active ||= nativeActiveStatuses.includes(job.status);
    waves.set(key, wave);
  }
  const groups = [...waves.values()].filter(wave => wave.workers.length > 1);
  for (const group of groups) {
    const name = group.wave?.goal ?? '';
    group.title = !name || name === 'Parallel wave' ? `${group.workers.length} workers` : `${name} · ${group.workers.length} workers`;
  }
  return groups;
}

/**
 * "3 running", "16 done", "2 failed, 14 done". `live` is the rule of the list
 * for a worker that runs: a finished worker keeps its last state until its
 * result is read, and it is not a running one then.
 */
export function waveOutcome(workers: Job[], live: (job: Job) => boolean): string {
  const running = workers.filter(live).length;
  const ended = workers.filter(job => !live(job) && !nativeActiveStatuses.includes(job.status)).map(job => job.status);
  const stopped = ended.filter(status => status === 'cancelled').length;
  const failed = ended.filter(status => !['completed', 'complete', 'done', 'cancelled'].includes(status)).length;
  if (running) return failed ? `${running} running, ${failed} failed` : `${running} running`;
  const done = workers.length - failed - stopped;
  return [[failed, 'failed'], [stopped, 'stopped'], [done, 'done']].filter(([n]) => n).map(([n, word]) => `${n} ${word}`).join(', ');
}
