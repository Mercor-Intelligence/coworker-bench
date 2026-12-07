// The desktop's own server, same origin. A refusal throws an Error carrying the HTTP `status` and the
// server's sentence as its message.
const API = '/api'

export const isNotFound = (error) => error?.status === 404
export const isConflict = (error) => error?.status === 409

/** Query string from an object, skipping absent values. Returns '' when nothing survives. */
export function query(params) {
  const pairs = Object.entries(params || {}).filter(([, v]) => v !== undefined && v !== null && v !== '')
  return pairs.length ? '?' + pairs.map(([k, v]) => `${k}=${encodeURIComponent(v)}`).join('&') : ''
}

export async function request(path, { method = 'GET', body, ...options } = {}) {
  const response = await fetch(API + path, {
    ...options,
    method,
    ...(body === undefined ? null : { headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) }),
  })
  const data = await response.json().catch(() => ({}))
  if (!response.ok) {
    const error = new Error(typeof data?.detail === 'string' ? data.detail : `The desktop answered ${response.status}`)
    error.status = response.status
    throw error
  }
  return data
}
