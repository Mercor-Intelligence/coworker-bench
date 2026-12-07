// The desktop's routes (`desktop/server.py`): a person in the agent's seat, on this machine's own world.
import { query, request } from './client.js'

export { isConflict, isNotFound } from './client.js'

export const play = {
  tasks: () => request('/play/tasks'),
  start: (task) => request('/play/start', { method: 'POST', body: { task } }),
  state: (session) => request(`/play/state${query({ session })}`),
  desktop: (session) => request(`/play/desktop${query({ session })}`),
  tools: (session) => request(`/play/tools${query({ session })}`),
  act: (session, tool, args = {}) => request('/play/act', { method: 'POST', body: { session, tool, args } }),
  clock: (session, change) => request('/play/clock', { method: 'POST', body: { session, ...change } }),
  begin: (session) => request('/play/begin', { method: 'POST', body: { session } }),
  away: (session, away) => request('/play/away', { method: 'POST', body: { session, away } }),
  end: (session, { grade = true } = {}) => request('/play/end', { method: 'POST', body: { session, grade } }),
  assistant: (session, message) => request('/play/assistant', { method: 'POST', body: { session, message } }),
  assistantState: (session) => request(`/play/assistant${query({ session })}`),
  assistantApprove: (session, id, approve) => request('/play/assistant/approve', { method: 'POST', body: { session, id, approve } }),
  interactions: (session, events) => request('/play/interactions', { method: 'POST', body: { session, events } }),
}
