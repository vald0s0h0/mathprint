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
  if (pathname.startsWith('/admin/')) return 'admin'
  return 'user'
}

export function currentZone(): Zone {
  return zoneOf(window.location.pathname)
}

/** En-têtes de toute requête authentifiée : jeton et zone de l'interface. */
export function authHeaders(): Record<string, string> {
  const token = getToken()
  return { ...(token ? { Authorization: `Bearer ${token}` } : {}), [ZONE_HEADER]: currentZone() }
}

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

/** `fetch` authentifié, seule porte vers l'API : jeton et zone posés, session expirée
 *  renvoyée à la connexion (401), jeton glissant renouvelé. Les en-têtes de l'appelant
 *  complètent ceux-ci. */
export async function authFetch(url: string, init: RequestInit = {}): Promise<Response> {
  const token = getToken()
  const headers = new Headers(init.headers)
  for (const [name, value] of Object.entries(authHeaders())) {
    if (!headers.has(name)) headers.set(name, value)
  }
  const res = await fetch(url, { ...init, headers })
  if (res.status === 401) {
    setToken(null)
    window.location.href = '/login'
    throw new ApiError(401, 'Session expirée')
  }
  // Session glissante. Le jeton n'est remplacé que s'il n'a pas changé entre-temps
  // (déconnexion ou nouveau mot de passe pendant que la requête était en vol).
  const renewed = res.headers.get('X-Session-Token')
  if (renewed && getToken() === token) setToken(renewed)
  return res
}

/** Erreur lisible d'une réponse en échec : le `detail` de FastAPI, sinon le statut. */
async function apiError(res: Response): Promise<ApiError> {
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
  return new ApiError(res.status, msg || res.statusText || `Erreur ${res.status}`)
}

/** Octets d'une route protégée (image, PDF) ; lève une ApiError lisible en cas d'échec. */
export async function authBlob(url: string, init: RequestInit = {}): Promise<Blob> {
  const res = await authFetch(url, init)
  if (!res.ok) throw await apiError(res)
  return res.blob()
}

async function request<T>(method: string, url: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = {}
  let payload: BodyInit | undefined
  if (body instanceof FormData) payload = body
  else if (body !== undefined) {
    headers['Content-Type'] = 'application/json'
    payload = JSON.stringify(body)
  }
  const res = await authFetch(url, { method, headers, body: payload })
  if (!res.ok) throw await apiError(res)
  return res.json()
}

// Téléchargement d'un fichier servi par une route PROTÉGÉE. Un simple
// <a href> ou window.open ne porte pas l'en-tête Authorization et se prend un
// 401 (même raison que components/AuthImg) : on récupère les octets en fetch
// authentifié, puis on déclenche l'enregistrement via une URL d'objet.
export async function download(url: string, fallbackName: string, init: RequestInit = {}): Promise<void> {
  // `no-cache` : ces fichiers sont réécrits en place (bilan, overlay…) ; sans
  // revalidation, le navigateur ressert l'ancienne version depuis son cache.
  const res = await authFetch(url, { cache: 'no-cache', ...init })
  if (!res.ok) throw await apiError(res)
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
  // révoquée plus tard : une révocation immédiate peut annuler le téléchargement (Safari)
  window.setTimeout(() => URL.revokeObjectURL(blobUrl), 60_000)
}

// Ouvre un fichier protégé (PDF) dans un nouvel onglet. L'onglet s'ouvre AVANT
// le fetch, dans le geste de l'utilisateur, sinon le navigateur le bloque.
export async function openFile(url: string): Promise<void> {
  const tab = window.open('', '_blank')
  try {
    // `no-cache` : même raison que download (fichier réécrit en place)
    const blobUrl = URL.createObjectURL(await authBlob(url, { cache: 'no-cache' }))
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
