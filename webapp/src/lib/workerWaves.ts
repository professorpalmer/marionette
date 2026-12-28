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

/** "3 running", "16 done", "2 failed, 14 done". */
export function waveOutcome(workers: Job[]): string {
  const count = (words: string[]) => workers.filter(job => words.includes(job.status)).length;
  const running = workers.filter(job => nativeActiveStatuses.includes(job.status)).length;
  const done = count(['completed', 'complete', 'done']);
  const stopped = count(['cancelled']);
  const failed = workers.length - running - done - stopped;
  if (running) return failed ? `${running} running, ${failed} failed` : `${running} running`;
  return [[failed, 'failed'], [stopped, 'stopped'], [done, 'done']].filter(([n]) => n).map(([n, word]) => `${n} ${word}`).join(', ');
}
