import { describe, expect, it } from 'vitest';
import type { Job } from '../lib/api';
import { localKey } from '../lib/localJobMetadata';
import { waveOutcome, workerWaves } from '../lib/workerWaves';

const ref = (job_id: string) => ({ job_id, incarnation: 'inc' });
const worker = (id: string, status: string, wave = 'local-wave-1'): Job => ({
  id, status, goal: id, local_ref: ref(id), metadata_key: localKey(ref(id)), parent_ref: ref(wave),
} as unknown as Job);

describe('workerWaves', () => {
  it('does not call a worker running when its result is on the way', () => {
    const late = { ...worker('b', 'running'), read_status: 'unavailable' } as Job;
    expect(waveOutcome([worker('a', 'running'), late, worker('c', 'failed')])).toBe('1 running, 1 failed');
    expect(waveOutcome([late, worker('c', 'failed')])).toBe('1 failed, 1 done');
    expect(workerWaves([late, worker('c', 'failed')], [])[0].active).toBe(false);
  });
});
