import type { RuntimeMode, StoryEngineCandidate } from './api'

export function selectStoryEngine(candidates: StoryEngineCandidate[], mode: RuntimeMode) {
  const local = candidates.find(candidate => candidate.loopback)
  const cloud = candidates.find(candidate => !candidate.loopback)
  return mode === 'local' ? local : mode === 'cloud' ? cloud : local ?? cloud
}
