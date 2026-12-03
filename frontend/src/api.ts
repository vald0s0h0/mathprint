// Client API : le navigateur n'a aucune logique de notation, l'API est l'autorité (§9.1).

export function getToken(): string | null {
  return localStorage.getItem('mathprint_token')
}

export function setToken(t: string | null) {
  if (t) localStorage.setItem('mathprint_token', t)
  else localStorage.removeItem('mathprint_token')
}

// Zone de l'interface d'où part la requête (onglets du haut, Atelier, admin).
// Côté API, l'administrateur est filtré sur SON profil de prof en zone « user »
// (il y voit ce que voit un prof) ; les droits, eux, suivent toujours le rôle.
export type Zone = 'user' | 'atelier' | 'admin'
export const ZONE_HEADER = 'X-KN-Zone'

export function zoneOf(pathname: string): Zone {
  if (pathname === '/atelier' || pathname.startsWith('/atelier/')) return 'atelier'
  if (pathname.startsWith('/admin/') || pathname === '/exercices') return 'admin'
  return 'user'
}

export function currentZone(): Zone {
  return zoneOf(window.location.pathname)
}

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

async function request<T>(method: string, url: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = {}
  const token = getToken()
  if (token) headers['Authorization'] = `Bearer ${token}`
  headers[ZONE_HEADER] = currentZone()
  let payload: BodyInit | undefined
  if (body instanceof FormData) payload = body
  else if (body !== undefined) {
    headers['Content-Type'] = 'application/json'
    payload = JSON.stringify(body)
  }
  const res = await fetch(url, { method, headers, body: payload })
  if (res.status === 401) {
    setToken(null)
    window.location.href = '/login'
    throw new ApiError(401, 'Session expirée')
  }
  // Session glissante. Le jeton n'est remplacé que s'il n'a pas changé entre-temps
  // (déconnexion ou nouveau mot de passe pendant que la requête était en vol).
  const renewed = res.headers.get('X-Session-Token')
  if (renewed && getToken() === token) setToken(renewed)
  if (!res.ok) {
    let msg = ''
    try {
      const data = await res.json()
      const detail = data?.detail
      if (typeof detail === 'string') msg = detail
      // 422 FastAPI : detail est une LISTE d'objets {loc, msg, type}
      else if (Array.isArray(detail)) msg = detail.map((d) => d?.msg || JSON.stringify(d)).join(' ; ')
      else if (detail != null) msg = JSON.stringify(detail)
      else if (data != null && Object.keys(data).length) msg = JSON.stringify(data)
    } catch { /* corps non-JSON : proxy, page HTML, ou vide */ }
    // res.statusText est VIDE en HTTP/2 : sans repli, la notif s'affichait sans
    // texte (« cadre vide »). On garantit toujours un message lisible.
    if (!msg) msg = res.statusText || `Erreur ${res.status}`
    throw new ApiError(res.status, msg)
  }
  return res.json()
}

// Téléchargement d'un fichier servi par une route PROTÉGÉE. Un simple
// <a href> ou window.open ne porte pas l'en-tête Authorization et se prend un
// 401 (même raison que components/AuthImg) : on récupère les octets en fetch
// authentifié, puis on déclenche l'enregistrement via une URL d'objet.
export async function download(url: string, fallbackName: string): Promise<void> {
  const token = getToken()
  // `no-cache` : ces fichiers sont réécrits en place (bilan, overlay…) ; sans
  // revalidation, le navigateur ressert l'ancienne version depuis son cache.
  const res = await fetch(url, {
    cache: 'no-cache',
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  })
  if (!res.ok) {
    let msg = ''
    try { msg = (await res.json())?.detail || '' } catch { /* corps non-JSON */ }
    throw new ApiError(res.status, msg || res.statusText || `Erreur ${res.status}`)
  }
  // le serveur nomme le fichier (Content-Disposition) ; on ne devine qu'à défaut
  const disposition = res.headers.get('Content-Disposition') || ''
  const match = /filename="?([^";]+)"?/.exec(disposition)
  const blobUrl = URL.createObjectURL(await res.blob())
  const a = document.createElement('a')
  a.href = blobUrl
  a.download = match?.[1] || fallbackName
  document.body.appendChild(a)
  a.click()
  a.remove()
  URL.revokeObjectURL(blobUrl)
}

// Ouvre un fichier protégé (PDF) dans un nouvel onglet. L'onglet s'ouvre AVANT
// le fetch, dans le geste de l'utilisateur, sinon le navigateur le bloque.
export async function openFile(url: string): Promise<void> {
  const tab = window.open('', '_blank')
  const token = getToken()
  try {
    // `no-cache` : même raison que download (fichier réécrit en place)
    const res = await fetch(url, { cache: 'no-cache', headers: token ? { Authorization: `Bearer ${token}` } : {} })
    if (!res.ok) {
      let msg = ''
      try { msg = (await res.json())?.detail || '' } catch { /* corps non-JSON */ }
      throw new ApiError(res.status, msg || res.statusText || `Erreur ${res.status}`)
    }
    const blobUrl = URL.createObjectURL(await res.blob())
    if (tab) tab.location.href = blobUrl
    else window.location.assign(blobUrl)
    window.setTimeout(() => URL.revokeObjectURL(blobUrl), 60_000)
  } catch (e) {
    tab?.close()
    throw e
  }
}

export const api = {
  get: <T>(url: string) => request<T>('GET', url),
  post: <T>(url: string, body?: unknown) => request<T>('POST', url, body),
  put: <T>(url: string, body?: unknown) => request<T>('PUT', url, body),
  patch: <T>(url: string, body?: unknown) => request<T>('PATCH', url, body),
  del: <T>(url: string) => request<T>('DELETE', url),
}
