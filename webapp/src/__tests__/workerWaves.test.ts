import { describe, expect, it } from 'vitest';
import type { Job } from '../lib/api';
import { localKey } from '../lib/localJobMetadata';
import { waveOutcome, workerWaves } from '../lib/workerWaves';

const ref = (job_id: string) => ({ job_id, incarnation: 'inc' });
const worker = (id: string, status: string, wave = 'local-wave-1'): Job => ({
  id, status, goal: id, local_ref: ref(id), metadata_key: localKey(ref(id)), parent_ref: ref(wave),
} as unknown as Job);
const parent = (goal: string): Job => ({
  id: 'local-wave-1', status: 'running', goal, job_kind: 'parallel_wave', local_ref: ref('local-wave-1'), metadata_key: localKey(ref('local-wave-1')),
} as unknown as Job);

const live = (job: Job) => job.read_status !== 'unavailable' && job.status === 'running';

describe('workerWaves', () => {
  it('makes one named group of the workers of one call', () => {
    const jobs = [worker('a', 'failed'), worker('b', 'running'), worker('c', 'completed', 'local-wave-2')];
    const [wave, ...rest] = workerWaves(jobs, [parent('Dugout redesign'), ...jobs]);
    expect(rest).toEqual([]);
    expect(wave).toMatchObject({ title: 'Dugout redesign · 2 workers', active: true });
    expect(wave.workers.map(j => j.id)).toEqual(['a', 'b']);
  });
  it('counts the workers when the group has no name', () => {
    const jobs = [worker('a', 'completed'), worker('b', 'completed')];
    expect(workerWaves(jobs, [parent('Parallel wave')])[0]).toMatchObject({ title: '2 workers', active: false });
    expect(workerWaves(jobs, [])[0].title).toBe('2 workers');
  });
  it('says the result in words', () => {
    expect(waveOutcome([worker('a', 'running'), worker('b', 'failed')], live)).toBe('1 running, 1 failed');
    expect(waveOutcome([worker('a', 'completed'), worker('b', 'failed'), worker('c', 'cancelled')], live)).toBe('1 failed, 1 stopped, 1 done');
  });
  it('does not call a worker running when its result is on the way', () => {
    const late = { ...worker('b', 'running'), read_status: 'unavailable' } as Job;
    expect(waveOutcome([worker('a', 'running'), late, worker('c', 'failed')], live)).toBe('1 running, 1 failed');
    expect(waveOutcome([late, worker('c', 'failed')], live)).toBe('1 failed, 1 done');
  });
});
