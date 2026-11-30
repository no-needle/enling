const KEY_JWT = 'taskhub_jwt'
const KEY_USER = 'taskhub_user'

export function getJwt() {
  return localStorage.getItem(KEY_JWT) || ''
}

export function getUser() {
  try {
    return JSON.parse(localStorage.getItem(KEY_USER) || 'null')
  } catch {
    return null
  }
}

export function setSession({ access_token, user }) {
  localStorage.setItem(KEY_JWT, access_token || '')
  localStorage.setItem(KEY_USER, JSON.stringify(user || null))
}

export function clearSession() {
  localStorage.removeItem(KEY_JWT)
  localStorage.removeItem(KEY_USER)
}

export function hasPerm(code) {
  const u = getUser()
  if (!u) return false
  const perms = u.permissions || []
  if (perms.includes('user:admin') && perms.includes('role:admin')) return true
  return perms.includes(code)
}

export function isLoggedIn() {
  return Boolean(getJwt())
}
