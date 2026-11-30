// A mail header, an address or a display name, reduced to the person's name.
export const nameFrom = (value) => (value || '').replace(/<.*>/, '').replace(/@.*$/, '').replace(/[._]/g, ' ').trim()
