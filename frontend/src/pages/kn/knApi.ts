// Client du service local « messagerie » (90-outils/messagerie du dépôt entreprise), servi par
// le proxy Vite sous /kn. Réservé à l'admin de l'édition centre ; aucune donnée ici.
import { api } from '../../api'

const B = '/kn/api'

export type Canal = 'whatsapp' | 'vocal' | 'email' | 'sms' | 'appel' | 'courrier' | 'visite' | 'telegram' | 'note' | 'telephone'

export type Brouillon = {
  id: number; cree: string; compte: string | null; compte_nom: string | null; contact: string | null
  contact_nom: string | null; etape: string | null; canal: Canal; destinataire: string | null; objet: string | null
  texte: string; texte_initial: string; proposition?: string | null; priorite: number; enjeu: string | null; raison: string | null
  envoi_prevu: string | null; envoi_effectif: string | null; creneau_debut: string | null; creneau_fin: string | null
  annuler_si_reponse: number; tache_faite: string | null; suite: { date: string; texte: string; attente: string | null } | null
  statut: string; valide_le: string | null; envoye_le: string | null; fil: string | null; repond_a: string | null
  travail_id: number | null; agent: string | null; evenement_agenda: string | null; erreur: string | null; note: string | null
}

export type Message = {
  id: string; canal: Canal; sens: 'entrant' | 'sortant' | 'note'; fil: string; adresse: string | null; nom: string | null
  compte: string | null; compte_nom?: string | null; contact: string | null; date: string; objet: string | null
  texte: string | null; media: string | null; media_type: string | null; transcription: string | null
  categorie: string | null; urgence: number | null; resume: string | null; statut: string; origine: string | null
  livraison: string | null
}

export type Fiche = {
  id: string; nom: string; nom_court: string; type: string; categorie: string | null; commune: string | null
  adresse: string | null; priorite: string | null; etape: string | null; etape_libelle: string | null
  interet: number | null; effectif: number | null; niveaux: string | null; objections: string | null
  telephones: string[] | null; email: string | null; geo: [number, number] | null; maj: string | null
  contacts: { id: string; nom: string | null; prenom: string | null; fonction: string | null; poste: string | null
    tel: string | null; whatsapp: string | null; email: string | null }[]
  contexte: string; journal: { date: string; type: string; texte: string }[]
  taches: { date: string; heure: string | null; texte: string; attente: string | null }[]
}

export type CompteCourt = { id: string; nom: string; nom_court: string; etape: string | null; priorite: string | null; commune: string | null; type: string | null }

export type Etat = {
  canaux: { canal: string; actif: boolean; ok: boolean; detail: string }[]
  compteurs: { a_valider: number; programmes: number; echecs: number; a_traiter: number; retours: number; travaux_en_attente: number }
  travail_en_cours: { id: number; type: string; compte: string | null } | null
  canaux_disponibles: string[]
  maintenant: string
}

export type Travail = {
  id: number; type: string; cle: string | null; compte: string | null; statut: string; cree: string; debut: string | null
  fin: string | null; agent: string | null; resume: string | null; cout: number | null; erreur: string | null; fichiers: string[]
}

export type Retour = { id: number; cree: string; cible_type: string; cible_id: string; categorie: string; texte: string | null; statut: string; correctif_id: number | null }
export type Correctif = { id: number; cree: string; retours: string; resume: string; diff: string; statut: string; decide_le: string | null }

export const kn = {
  etat: () => api.get<Etat>(`${B}/etat`),
  brouillons: (statut: string, compte?: string) =>
    api.get<Brouillon[]>(`${B}/brouillons?statut=${statut}${compte ? `&compte=${compte}` : ''}`),
  brouillon: (id: number) => api.get<{ brouillon: Brouillon; fil: Message[]; fiche: Fiche | null; travail: Travail | null }>(`${B}/brouillons/${id}`),
  modifier: (id: number, modifs: Partial<Brouillon>) => api.patch<Brouillon>(`${B}/brouillons/${id}`, modifs),
  valider: (id: number, modifs: Partial<Brouillon>, quand?: string | null) =>
    api.post<Brouillon>(`${B}/brouillons/${id}/valider`, { modifs, quand: quand || null }),
  refuser: (id: number, motif?: string) => api.post(`${B}/brouillons/${id}/refuser`, { motif: motif || null }),
  deprogrammer: (id: number) => api.post(`${B}/brouillons/${id}/deprogrammer`),
  reviser: (id: number, commentaire: string) =>
    api.post<{ travail: number }>(`${B}/brouillons/${id}/reviser`, { commentaire }),
  creer: (b: Partial<Brouillon>) => api.post<Brouillon>(`${B}/brouillons`, b),
  messages: (vue: string) => api.get<Message[]>(`${B}/messages?vue=${vue}`),
  fil: (compte: string | null, fil: string | null) =>
    api.get<Message[]>(`${B}/fil?${compte ? `compte=${compte}` : `fil=${encodeURIComponent(fil || '')}`}`),
  rattacher: (id: string, compte: string) => api.post(`${B}/messages/${encodeURIComponent(id)}/rattacher`, { compte }),
  statutMessage: (id: string, statut: string) => api.post(`${B}/messages/${encodeURIComponent(id)}/statut`, { statut }),
  comptes: () => api.get<CompteCourt[]>(`${B}/comptes`),
  compte: (id: string) => api.get<{ fiche: Fiche; fil: Message[]; brouillons: Brouillon[] }>(`${B}/comptes/${id}`),
  note: (compte: string | null, texte: string) => api.post(`${B}/notes`, { compte, texte }),
  demande: (compte: string, consigne: string) => api.post(`${B}/demandes`, { compte, consigne }),
  revue: () => api.post<{ resultat: string }>(`${B}/revue`),
  plan: () => api.post(`${B}/plan`),
  agenda: (du: string, au: string) => api.get<{ evenements: EvtAgenda[]; taches: TacheAgenda[]; erreur: string | null }>(
    `${B}/agenda?du=${encodeURIComponent(du)}&au=${encodeURIComponent(au)}`),
  creneaux: (type: string, nombre = 8) => api.get<{ debut: string; fin: string }[]>(`${B}/agenda/creneaux?type=${type}&nombre=${nombre}`),
  retour: (cible_type: string, cible_id: string | number, categorie: string, texte: string, maintenant = false) =>
    api.post(`${B}/retours`, { cible_type, cible_id, categorie, texte, maintenant }),
  retours: () => api.get<{ retours: Retour[]; correctifs: Correctif[] }>(`${B}/retours`),
  appliquer: (id: number) => api.post<{ redemarrer: boolean; fichiers: string[] }>(`${B}/correctifs/${id}/appliquer`),
  rejeter: (id: number) => api.post(`${B}/correctifs/${id}/rejeter`),
  correcteur: () => api.post(`${B}/correcteur`),
  travaux: () => api.get<Travail[]>(`${B}/travaux`),
  travail: (id: number) => api.get<Travail & { charge: unknown; sortie: unknown; fichiers: Record<string, string> }>(`${B}/travaux/${id}`),
  objectifs: () => api.get<{ objectifs: Record<string, Record<string, number> | number>; semaine_du: string; realise: Record<string, number> }>(`${B}/objectifs`),
  media: (id: string) => `${B}/medias/${encodeURIComponent(id)}`,
}

export type EvtAgenda = { id: string; titre: string; debut: string; fin: string; journee: boolean; type: 'occupe' | 'kn' | 'propose'; brouillon?: number; compte?: string; calendrier?: string }
export type TacheAgenda = { date: string; heure: string | null; texte: string; compte: string | null; attente: string | null }

// Abidjan est à UTC+0 toute l'année (pas d'heure d'été) : l'heure affichée est l'heure UTC.
const FUSEAU = 'Africa/Abidjan'
export function heure(iso: string | null | undefined, avecJour = true): string {
  if (!iso) return ''
  const d = new Date(iso)
  return d.toLocaleString('fr-FR', {
    timeZone: FUSEAU, hour: '2-digit', minute: '2-digit',
    ...(avecJour ? { weekday: 'short', day: '2-digit', month: '2-digit' } : {}),
  })
}
export function versChamp(iso: string | null | undefined): string {
  return iso ? new Date(iso).toISOString().slice(0, 16) : ''
}
export function depuisChamp(v: string): string | null {
  return v ? `${v}:00+00:00` : null
}

export const LIBELLE_CANAL: Record<string, string> = {
  whatsapp: 'WhatsApp', vocal: 'Note vocale', email: 'E-mail', sms: 'SMS', appel: 'Appel', courrier: 'Courrier',
  visite: 'Visite', telegram: 'Telegram', note: 'Note', telephone: 'Téléphone',
}
export const MANUELS = ['appel', 'courrier', 'visite']
export const CATEGORIES_ERREUR: { value: string; label: string }[] = [
  { value: 'ton', label: 'Ton' }, { value: 'trop-long', label: 'Trop long' }, { value: 'fait-faux', label: 'Fait inventé' },
  { value: 'compte', label: 'Mauvais compte' }, { value: 'canal', label: 'Mauvais canal' },
  { value: 'moment', label: 'Mauvais moment' }, { value: 'fiche', label: 'Fiche mal mise à jour' },
  { value: 'tri', label: 'Mauvais tri' }, { value: 'autre', label: 'Autre' },
]
