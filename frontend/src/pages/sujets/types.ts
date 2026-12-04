// Types partagés de l'assistant de création de sujets (backend : routers/sujets.py).
export type Kind = 'flash' | 'varie' | 'probleme' | 'remediation' | 'examen'
export type Mode = 'cv' | 'ocr1' | 'ocrn'
export type Diff = 'commun' | 'niveau' | 'perso'

export type SujetSettings = {
  pages: number; note: 'control' | 'training'; base: number; modes: Mode[]
  diff: Diff; n_levels: number; guides: boolean; guides_all: boolean; reach: number
  anticheat: boolean; assignments?: Record<string, string>
}

export type KindInfo = { kind: Kind; label: string; exam: string | null; defaults: SujetSettings }

export type ClassInfo = {
  subject_id: string; grade_level: string; program_id: string
  classes: { id: string; name: string; corrected: number; students: { id: string; name: string; level: number | null }[] }[]
  levels: { level: number; count: number }[]
  kinds: KindInfo[]
}

export type PlanItem = {
  n: number; role: string; role_label: string; competency_ids: string[]; codes: string[]
  response_type: string; level: number; size: string; source: 'bank' | 'new' | 'adapt'
  exercise_id: string | null; height_pt: number; seconds: number; points?: number | string
  situation?: boolean; write?: 'big' | 'small' | null; relu?: boolean; fill?: boolean
  ask?: string; palier?: number; students_in_need?: number; replaced?: string; status?: string
}
export type PlanVersion = { key: string; label: string; levels: [number, number]; items: PlanItem[] }

export type ReadySujet = {
  id: string; title: string; coverage: number; pages: number; modes: Mode[]; uses: number
  relu: boolean; items: number
}

export type Sujet = {
  id: string; title: string; kind: Kind; status: string; settings: SujetSettings
  competency_ids: string[]; class_ids: string[]; prompt: string; plan: PlanVersion[]
  summary: { new: number; adapt: number; bank: number; minutes: number; tokens_estimate: number }
  progress: { step?: string; message?: string; log?: { at: string; step: string; message: string }[]
    retry_at?: string | null; engine?: string; warnings?: string[]; consigne_non_suivie?: string[] }
  queue_position: number | null; source_sujet_id: string | null; error_message: string | null
  ready?: ReadySujet[]
}

export const MODE_INFO: Record<Mode, { label: string; desc: string; color: string; weight: number }> = {
  cv: { label: 'Computer Vision', desc: 'QCM, grilles, relier, figures à compléter et tracés · corrigé aussitôt', color: 'indigo', weight: 60 },
  ocr1: { label: 'OCR simple', desc: 'réponse courte, trous, tableau · lue sur une ligne', color: 'teal', weight: 25 },
  ocrn: { label: 'OCR multiligne', desc: 'rédaction · corrigée par l’IA, cas douteux revus', color: 'pink', weight: 15 },
}
export const MODES: Mode[] = ['cv', 'ocr1', 'ocrn']

export const KIND_TEXT: Record<Kind, string> = {
  flash: 'Exercices courts pour revoir les bases',
  varie: 'Du plus simple au plus difficile, un problème à la fin',
  probleme: 'Tout le sujet est un problème, en trois paliers',
  remediation: 'Chaque élève travaille ses lacunes de l’année',
  examen: 'Exercices type examen, gabarit officiel',
}

export const SOURCE_LABEL: Record<string, { label: string; color: string }> = {
  bank: { label: 'Banque', color: 'indigo' },
  adapt: { label: 'Adapté (nouvelle version)', color: 'grape' },
  new: { label: 'Nouveau', color: 'teal' },
}

export function shares(modes: Mode[], kind: Kind | null): { mode: Mode; pct: number }[] {
  const on = MODES.filter((m) => modes.includes(m) && !(kind === 'flash' && m === 'ocrn'))
  const total = on.reduce((n, m) => n + MODE_INFO[m].weight, 0) || 1
  return on.map((m) => ({ mode: m, pct: Math.round((MODE_INFO[m].weight / total) * 100) }))
}

// Bandes égales sur l'échelle 1-10, sans trou ni chevauchement : miroir de
// services/sujets/catalog.level_bands.
export function bands(n: number): [number, number][] {
  const tops = Array.from({ length: n }, (_, i) => Math.floor(((i + 1) * 10) / n + 0.5))
  return tops.map((top, i) => [i ? tops[i - 1] + 1 : 1, top] as [number, number])
}

// Formats lisibles par le professeur (les identifiants techniques restent côté serveur).
export const FORMAT_LABEL: Record<string, string> = {
  qcm_single: 'QCM', qcm_multiple: 'QCM à plusieurs réponses', checkbox_grid: 'Grille à cocher',
  matching: 'Relier', short_text: 'Réponse courte', multi_blank: 'Texte à trous',
  table_fill: 'Tableau à remplir', multiline_text: 'Rédaction', composite: 'Situation en plusieurs parties',
  geo_construction: 'Figure à compléter ou tracé',
}
export const formatLabel = (t: string) => FORMAT_LABEL[t] ?? t

// Points à la française : 2,5 et non 2.5.
export const fmtPoints = (p: number | string | undefined | null) =>
  p == null || p === '' ? '—' : typeof p === 'number' ? String(p).replace('.', ',') : p
