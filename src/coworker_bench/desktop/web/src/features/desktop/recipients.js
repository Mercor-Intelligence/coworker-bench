const ADDRESS = /^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$/

/** Every `Name <address>` or bare address in mail header fields, as {name, address}. */
export function contactsIn(fields) {
  const out = []
  for (const field of fields) {
    for (const part of String(field || '').split(/[,;]/)) {
      const m = part.match(/^\s*"?([^"<]*?)"?\s*<([^>]+)>\s*$/)
      const address = (m ? m[2] : part).trim().toLowerCase()
      if (ADDRESS.test(address)) out.push({ name: (m?.[1] || '').trim(), address })
    }
  }
  return out
}

/** The From/To/Cc lines quoted inside a forwarded or replied-to mail body: addresses the reader has seen. */
export function quotedHeaders(body) {
  return [...String(body || '').matchAll(/^\s*>?\s*(?:From|To|Cc):\s*(.+)$/gim)].map((m) => m[1])
}

/** One entry per address, the first non-empty name winning. */
export function mergeContacts(...lists) {
  const byAddress = new Map()
  for (const c of lists.flat()) {
    const seen = byAddress.get(c.address)
    if (!seen) byAddress.set(c.address, { ...c })
    else if (!seen.name && c.name) seen.name = c.name
  }
  return [...byAddress.values()].sort((a, b) => (a.name || a.address).localeCompare(b.name || b.address))
}

/**
 * A comma-separated recipient field → {addresses, unknown}. A token without an `@` is a name: it
 * resolves when exactly one contact's name matches it, ignoring case; anything else is `unknown`,
 * and the send is refused before it reaches the mail tool.
 */
export function resolveRecipients(text, contacts) {
  const addresses = []
  const unknown = []
  for (const raw of String(text || '').split(/[,;\n]/).map((t) => t.trim()).filter(Boolean)) {
    const token = raw.match(/<([^>]+)>/)?.[1] || raw
    if (token.includes('@')) {
      // A pasted row ("Name<TAB>address") reaches the mail tool as one invalid address unless the address is picked out of it.
      const found = token.split(/\s+/).filter((word) => ADDRESS.test(word))
      if (found.length) addresses.push(...found)
      else unknown.push(raw)
      continue
    }
    const wanted = token.toLowerCase().replace(/\s+/g, ' ')
    const hits = contacts.filter((c) => (c.name || '').toLowerCase() === wanted)
    if (hits.length === 1) addresses.push(hits[0].address)
    else unknown.push(raw)
  }
  return { addresses, unknown }
}

/** A recipient field as its finished entries and the one still being typed (after the last comma). */
export function splitField(text) {
  const parts = String(text || '').split(',')
  const typing = parts.pop().trimStart()
  return { chosen: parts.map((p) => p.trim()).filter(Boolean), typing }
}

export const joinField = (chosen, typing = '') => `${chosen.map((c) => `${c}, `).join('')}${typing}`

export const entryOf = (contact) => (contact.name ? `${contact.name} <${contact.address}>` : contact.address)

/** Contacts whose name or address contains what is typed, without those already in the field. */
export function suggest(contacts, typing, chosen, limit = 6) {
  const taken = new Set(resolveRecipients(chosen.join(', '), contacts).addresses.map((a) => a.toLowerCase()))
  const wanted = typing.trim().toLowerCase()
  return contacts
    .filter((c) => !taken.has(c.address) && (!wanted || (c.name || '').toLowerCase().includes(wanted) || c.address.includes(wanted)))
    .slice(0, limit)
}

/** How one finished entry reads on its chip, and whether it has an address to go to. */
export function chipOf(entry, contacts) {
  const { addresses } = resolveRecipients(entry, contacts)
  if (!addresses.length) return { label: entry, known: false }
  const address = addresses[0].toLowerCase()
  return { label: contacts.find((c) => c.address === address)?.name || addresses[0], known: true }
}
