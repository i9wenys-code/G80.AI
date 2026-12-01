import assert from 'node:assert/strict'
import test from 'node:test'
import { selectStoryEngine } from './storyEngine.ts'

const local = { provider_id: 'custom', loopback: true, model: 'local-qwen' }
const cloud = { provider_id: 'openai', loopback: false, model: 'gpt-4o' }

test('local mode never displays a cloud engine as its selected engine', () => {
  assert.equal(selectStoryEngine([cloud], 'local'), undefined)
  assert.equal(selectStoryEngine([cloud, local], 'local'), local)
})
test('cloud mode never displays a local engine as its selected engine', () => {
  assert.equal(selectStoryEngine([local], 'cloud'), undefined)
  assert.equal(selectStoryEngine([local, cloud], 'cloud'), cloud)
})
test('hybrid prefers the local engine regardless of catalog ordering', () => {
  assert.equal(selectStoryEngine([cloud, local], 'hybrid'), local)
  assert.equal(selectStoryEngine([cloud], 'hybrid'), cloud)
  assert.equal(selectStoryEngine([], 'hybrid'), undefined)
})
