// Modale « Affiner la correction » (§9.5) : le lot est corrigé, l'overlay
// attend d'être imprimé. Le professeur parcourt les copies scannées AVEC leur
// overlay de correction, élève par élève, page par page : à gauche le scan, à
// droite son SQUELETTE (contours de la page imprimée, en bleu clair) où est
// posé, remis au propre, tout ce qui est parti en correction — valeurs lues,
// coches et liaisons vues, tracés retrouvés. Il corrige une note en réécrivant
// simplement la réponse de l'élève : le serveur la renote et reconsolide la
// copie (backend services.refine). Toute modification est journalisée
// (services.review_log) pour améliorer la lecture.
//
// Mode `review` : la même fenêtre AVANT la correction (ouverte à la fin
// d'OCRiser) — on corrige la lecture, sans note, puis « Lancer la correction ».
// « OK » régénère l'overlay du lot — les autres copies sont rendues à
// l'identique, à la même place dans la pile — puis ferme.
//
// Fluidité : la liste des copies est légère ; chaque copie (pages, réponses
// cliquables) et ses aperçus JPEG se chargent à la demande, et les copies
// voisines sont préchargées — images déjà décodées — pendant que le
// professeur lit la copie courante.
import {
  ActionIcon, Alert, Badge, Box, Button, Center, Checkbox, Divider, Group, Kbd, Loader,
  Modal, NumberInput, Radio, ScrollArea, Select, Stack, Table, Text,
  TextInput, Tooltip, UnstyledButton,
  type ComboboxItem, type OptionsFilter,
} from '@mantine/core'
import { useElementSize } from '@mantine/hooks'
import { notifications } from '@mantine/notifications'
import {
  ArrowLeft, Check, ChevronLeft, ChevronRight, Printer,
  RefreshCw, Search, X, ZoomIn, ZoomOut,
} from 'lucide-react'
import {
  useCallback, useEffect, useMemo, useReducer, useRef, useState,
  type KeyboardEvent as ReactKeyboardEvent,
} from 'react'
import { api, authBlob, openFile } from '../api'
import MathText, { MathAnswer } from './MathText'
import FeedbackEditor from './FeedbackEditor'
import PrintButton from './PrintButton'
import { count } from '../utils/plural'

type CopyEntry = {
  copy_id: string; student: string; note: string | null; points: string | null
  // aperçu du sujet : pages de la copie dans subject_batch.pdf
  subject?: { pages: number; offset: number }
}
type Rect = { x: number; y: number; w: number; h: number }
type Zone = {
  response_id: string; sequence: number; response_type: string
  points: number; bareme: number; full: boolean; rect: Rect
}
type SkZone = {
  response_id: string; sequence: number; response_type: string
  rect: Rect; text?: string; teacher?: boolean; points?: number; bareme?: number
  boxes?: (Rect & { on: boolean })[]
  cells?: (Rect & { index: number; text: string })[]
  links?: number[][]
  drawing?: { name: string; state: string; points: number[][] }[]
}
type Skeleton = { width: number; height: number; exact: boolean
  paths: { kind: string; d: string }[]; zones: SkZone[] }
type CopyPage = {
  page_id: string; index: number; page_no: number; version: string
  has_scan: boolean; zones: Zone[]
  skeleton?: Skeleton
  // aperçu du sujet : image de la page (sinon l'aperçu de correction par défaut)
  src?: string
}
type CopyView = {
  copy_id: string; student: string; note: string | null; points: string | null
  pages: CopyPage[]
  /** Appréciation rédigée (paragraphes ; « $$…$$ » = formule seule), ou null. */
  appreciation?: string[] | null
  /** Version de l'appréciation : l'aperçu imprimé est rechargé quand elle change. */
  appreciation_key?: string | null
}
type ReadingErrors = { count: number; false_positives: number }
type RefineStatus = { stale: boolean; rebuilding: boolean; error: string | null; overlay_printed: boolean
  reading_errors?: ReadingErrors }
type Overview = RefineStatus & {
  batch_id: string; assessment_id: string; title: string; copies: CopyEntry[]
}
type EditKind = 'qcm' | 'grid' | 'matching' | 'cells' | 'text' | 'points'
// grille : une ligne vaut -1 (rien), une colonne, ou une liste de colonnes (double coche)
type GridRow = number | number[]
type Answer = { selected_choices?: GridRow[]; selected_pairs?: number[][]; cells?: string[]; text?: string }
// ce que le journal de revue a retenu d'une modification
type ReadingFlag = { reading_error: boolean; false_positive: boolean
  prior_provider: string | null; prior_confidence: number | null }
type Detail = {
  response_id: string; group_label: string; sequence: number; response_type: string
  edit_kind: EditKind; answer: Answer
  expected: { correct?: number[]; pairs?: number[][] } & Record<string, unknown>
  expected_display: string; correction: string
  current_points: number; bareme_points: number; decision_source: string; cancelled: boolean
  reason_code: string
  feedback_options: string[]; feedback_text: string
  ocr_text: string; ocr_latex: string
  choices: string[]
  grid: { rows: string[]; correct: (number | null)[]; cols: string[] } | null
  matching: { left: string[]; right: string[]; pairs: number[][] } | null
  cells: { index: number; label: string; expected_display: string
           auto_credit: number | null; teacher_credit: number | null }[]
}
type ApplyResult = RefineStatus & { copy: CopyView | null; uncertain: boolean; reason: string
  remaining_ocr?: number; reading_flag?: ReadingFlag | null }

// Paragraphe d'appréciation qui n'est qu'une formule : « $$…$$ ».

// A4 portrait : toutes les pages scannées sont recalées sur ce format.
const PAGE_RATIO = 210 / 297
// panneau de droite : il prend la largeur que les pages (ajustées à la hauteur) laissent
const SIDEBAR_MIN = 400
const SIDEBAR_MAX = 760

// L'appréciation de la copie telle qu'elle s'imprime (fiche en cartes ou lettre), en image.
// Un clic l'ouvre en grand dans un onglet.
function AppreciationPreview({ copyId, version, width }: { copyId: string; version: string; width: number }) {
  const [url, setUrl] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)
  const current = useRef<string | null>(null)
  // largeur demandée par paliers de 100 px (écran Retina compris) : peu de rendus
  const px = Math.min(2000, Math.ceil((width * (window.devicePixelRatio || 1)) / 100) * 100)
  useEffect(() => {
    let alive = true
    setFailed(false)
    authBlob(`/api/scans/copies/${copyId}/appreciation.png?w=${px}&v=${version}`)
      .then((b) => {
        if (!alive) return
        const next = URL.createObjectURL(b)
        if (current.current) URL.revokeObjectURL(current.current)
        current.current = next
        setUrl(next)
      })
      .catch(() => { if (alive) setFailed(true) })
    return () => { alive = false }
  }, [copyId, version, px])
  useEffect(() => () => { if (current.current) URL.revokeObjectURL(current.current) }, [])
  return (
    <Box style={{ width, aspectRatio: '210 / 297', background: '#fff', borderRadius: 6,
      border: '1px solid var(--mp-border-subtle)', boxShadow: '0 1px 4px rgba(0,0,0,.08)',
      overflow: 'hidden', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
      {url ? (
        <img src={url} alt="Aperçu de l’appréciation" title="Ouvrir en grand"
          style={{ width: '100%', display: 'block', cursor: 'zoom-in' }}
          onClick={() => { openFile(`/api/scans/copies/${copyId}/appreciation.png?w=1600&v=${version}`).catch(() => {}) }} />
      ) : failed ? (
        <Text size="xs" c="dimmed">Aperçu indisponible</Text>
      ) : <Loader size="sm" />}
    </Box>
  )
}
const PAGE_GAP = 16

const fmtPts = (v: number) => (Math.round(v * 1000) / 1000).toString().replace('.', ',')
const sleep = (ms: number) => new Promise((ok) => setTimeout(ok, ms))
const previewKey = (p: CopyPage) => `${p.page_id}:${p.version}`
const previewSrc = (copyId: string, p: CopyPage) =>
  p.src ?? (p.version === 'scan' ? `/api/scans/review/pages/${p.page_id}/scan`
    : `/api/scans/refine/copies/${copyId}/pages/${p.page_id}/preview?v=${p.version}`)

const TYPE_LABELS: Record<string, string> = {
  qcm_single: 'QCM', qcm_multiple: 'QCM', checkbox_grid: 'Grille', matching: 'Liaisons',
  table_fill: 'Tableau', multi_blank: 'Cases', short_text: 'Réponse courte',
  multiline_text: 'Rédaction', composite: 'Rédaction', manual_drawing: 'Tracé',
}

// « Ex. 5a / 5b / 5c » : les sous-questions d'un exercice partagent son
// numéro ; elles sont lettrées dans l'ordre de la copie, comme à l'impression.
function zoneLabels(pages: CopyPage[]): Map<string, string> {
  const bySeq = new Map<number, { z: Zone; page: number }[]>()
  for (const p of pages) {
    for (const z of p.zones) {
      const group = bySeq.get(z.sequence) ?? []
      group.push({ z, page: p.index })
      bySeq.set(z.sequence, group)
    }
  }
  const out = new Map<string, string>()
  for (const [seq, group] of bySeq) {
    group.sort((a, b) => a.page - b.page || a.z.rect.y - b.z.rect.y || a.z.rect.x - b.z.rect.x)
    group.forEach(({ z }, i) => out.set(z.response_id,
      group.length > 1 ? `Ex. ${seq}${String.fromCharCode(97 + i)}` : `Ex. ${seq}`))
  }
  return out
}

function scoreColor(points: number, bareme: number): string {
  if (bareme <= 0) return 'gray'
  if (points >= bareme - 1e-6) return 'green'
  return points > 0 ? 'orange' : 'red'
}

// recherche d'élève insensible à la casse ET aux accents (« elo » → Élodie),
// chaque mot tapé devant figurer dans le nom
const fold = (s: string) => s.normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase()
const studentFilter: OptionsFilter = ({ options, search }) => {
  const words = fold(search).split(/\s+/).filter(Boolean)
  return options.filter((o) => !('group' in o)
    && words.every((w) => fold((o as ComboboxItem).label).includes(w)))
}

// --------------------------------------------------------------- aperçus

type PreviewJob = {
  key: string; src: string; resolve: (url: string) => void; reject: (e: Error) => void
}

/** Aperçus JPEG authentifiés (fetch + jeton → URL d'objet), décodés AVANT
 *  affichage, mis en cache (LRU) et chargés par une petite file à priorité :
 *  la copie affichée passe devant les préchargements, deux rendus à la fois
 *  au plus pour ne pas saturer le NAS. */
class PreviewLoader {
  private urls = new Map<string, string>()
  private pending = new Map<string, Promise<string>>()
  private queue: PreviewJob[] = []
  private active = 0
  private protectedKeys = new Set<string>()
  private disposed = false

  constructor(private onReady: () => void, private max = 40, private concurrency = 2) {}

  has(key: string): boolean { return this.urls.has(key) }

  get(key: string): string | undefined {
    const url = this.urls.get(key)
    if (url) { this.urls.delete(key); this.urls.set(key, url) }   // LRU : récent
    return url
  }

  load(key: string, src: string, urgent = false): Promise<string> {
    const ready = this.get(key)
    if (ready) return Promise.resolve(ready)
    const inflight = this.pending.get(key)
    if (inflight) {
      if (urgent) {   // déjà en file : remonte en tête
        const i = this.queue.findIndex((j) => j.key === key)
        if (i > 0) this.queue.unshift(...this.queue.splice(i, 1))
      }
      return inflight
    }
    const promise = new Promise<string>((resolve, reject) => {
      const job = { key, src, resolve, reject }
      if (urgent) this.queue.unshift(job)
      else this.queue.push(job)
    })
    this.pending.set(key, promise)
    this.pump()
    return promise
  }

  /** Abandonne les préchargements en file devenus inutiles (navigation). */
  prune(wanted: Set<string>) {
    const dropped = this.queue.filter((j) => !wanted.has(j.key))
    this.queue = this.queue.filter((j) => wanted.has(j.key))
    for (const j of dropped) {
      this.pending.delete(j.key)
      j.reject(new Error('abandonné'))
    }
  }

  /** Pages de la copie affichée : jamais évincées du cache. */
  protect(keys: Set<string>) { this.protectedKeys = keys }

  dispose() {
    this.disposed = true
    for (const j of this.queue) j.reject(new Error('fermé'))
    this.queue = []
    for (const url of this.urls.values()) URL.revokeObjectURL(url)
    this.urls.clear()
    this.pending.clear()
  }

  private pump() {
    while (this.active < this.concurrency && this.queue.length) {
      const job = this.queue.shift()!
      this.active++
      this.fetchJob(job).finally(() => { this.active--; this.pump() })
    }
  }

  private async fetchJob(job: PreviewJob) {
    try {
      const url = URL.createObjectURL(await authBlob(job.src))
      try {
        const img = new Image()
        img.src = url
        await img.decode()     // affichage instantané : décodé hors écran
      } catch { /* l'<img> retentera lui-même */ }
      if (this.disposed) { URL.revokeObjectURL(url); return }
      this.urls.set(job.key, url)
      this.evict()
      job.resolve(url)
      this.onReady()
    } catch (e) {
      job.reject(e as Error)
    } finally {
      this.pending.delete(job.key)
    }
  }

  private evict() {
    for (const [key, url] of this.urls) {
      if (this.urls.size <= this.max) break
      if (this.protectedKeys.has(key)) continue
      this.urls.delete(key)
      URL.revokeObjectURL(url)
    }
  }
}

// --------------------------------------------------------------- page

function PageView({ page, src, stale, width, height, selectedId, changed, labels, onPick }: {
  page: CopyPage; src?: string; stale: boolean; width: number; height: number
  selectedId: string | null; changed: Set<string>; labels: Map<string, string>
  onPick: (responseId: string) => void
}) {
  return (
    <Box style={{ position: 'relative', width, height, flexShrink: 0, background: '#fff',
      boxShadow: '0 1px 4px rgba(0,0,0,.18), 0 8px 24px rgba(0,0,0,.10)', borderRadius: 2 }}>
      {src ? (
        <img src={src} alt={`Page ${page.index + 1} corrigée`} draggable={false}
          style={{ width: '100%', height: '100%', display: 'block', userSelect: 'none' }} />
      ) : (
        <Center h="100%"><Loader size="sm" color="gray" /></Center>
      )}
      {src && stale && (
        <Loader size="xs" color="indigo" style={{ position: 'absolute', top: 10, right: 10 }} />
      )}
      {!page.has_scan && src && (
        <Badge size="xs" color="gray" variant="light"
          style={{ position: 'absolute', bottom: 8, left: 8 }}>scan indisponible</Badge>
      )}
      {page.zones.map((z) => {
        const selected = z.response_id === selectedId
        const edited = changed.has(z.response_id)
        const label = labels.get(z.response_id) ?? `Ex. ${z.sequence}`
        return (
          <Tooltip key={z.response_id} openDelay={350} withArrow
            label={`${label} — ${fmtPts(z.points)}/${fmtPts(z.bareme)} · cliquer pour modifier`}>
            <button type="button" className="mp-refine-zone"
              aria-label={label.replace('Ex.', 'Exercice')}
              onClick={() => onPick(z.response_id)}
              data-selected={selected || undefined} data-edited={edited || undefined}
              style={{ position: 'absolute', left: `${z.rect.x * 100}%`, top: `${z.rect.y * 100}%`,
                width: `${z.rect.w * 100}%`, height: `${z.rect.h * 100}%` }} />
          </Tooltip>
        )
      })}
    </Box>
  )
}

// --------------------------------------------------------------- squelette

const SK_LINE = '#9ec5fe'          // contours : bleu clair
const SK_INK = '#1c3d7a'           // ce qui part en correction : bleu encre

/** Valeur lue posée dans sa case, rendue comme une formule si c'est du LaTeX. */
function SkText({ r, text, size, align = 'center' }: {
  r: Rect; text: string; size: number; align?: 'center' | 'left'
}) {
  return (
    <foreignObject x={r.x} y={r.y} width={r.w} height={r.h}>
      <div style={{ width: '100%', height: '100%', display: 'flex', overflow: 'hidden',
        alignItems: align === 'center' ? 'center' : 'flex-start',
        justifyContent: align === 'center' ? 'center' : 'flex-start',
        padding: align === 'center' ? 0 : '3px 4px', boxSizing: 'border-box',
        color: SK_INK, fontSize: size, lineHeight: 1.15, whiteSpace: 'pre-wrap' }}>
        {/[\\^_{}]/.test(text) ? <MathAnswer text={text} fallback="" /> : text}
      </div>
    </foreignObject>
  )
}

/** Squelette de la page imprimée (contours seuls) + la synthèse de ce qui a été lu. */
function SkeletonView({ sk, width, height, selectedId, changed, labels, onPick }: {
  sk: Skeleton; width: number; height: number
  selectedId: string | null; changed: Set<string>; labels: Map<string, string>
  onPick: (responseId: string) => void
}) {
  return (
    <Box style={{ position: 'relative', width, height, flexShrink: 0, background: '#fff',
      boxShadow: '0 1px 4px rgba(0,0,0,.18), 0 8px 24px rgba(0,0,0,.10)', borderRadius: 2 }}>
      <svg viewBox={`0 0 ${sk.width} ${sk.height}`} width={width} height={height}
        style={{ display: 'block' }} aria-label="Squelette de la page : ce qui est parti en correction">
        <rect x={0.5} y={0.5} width={sk.width - 1} height={sk.height - 1} fill="#fff" stroke={SK_LINE} strokeWidth={1} />
        {sk.paths.map((p, i) => (
          <path key={i} d={p.d} fill="none" stroke={SK_LINE} strokeWidth={p.kind === 'card' ? 0.9 : 0.7} />
        ))}
        {sk.zones.map((z) => (
          <g key={z.response_id}>
            {(z.boxes ?? []).filter((b) => b.on).map((b, i) => (
              <rect key={i} x={b.x} y={b.y} width={b.w} height={b.h} fill={SK_INK} />
            ))}
            {(z.links ?? []).map(([x1, y1, x2, y2], i) => (
              <line key={i} x1={x1} y1={y1} x2={x2} y2={y2} stroke={SK_INK} strokeWidth={1.4} strokeLinecap="round" />
            ))}
            {(z.drawing ?? []).map((el, i) => (
              <polyline key={i} points={el.points.map((p) => p.join(',')).join(' ')} fill="none"
                stroke={SK_INK} strokeWidth={1} strokeDasharray={el.state === 'present' ? undefined : '3 3'}
                opacity={el.state === 'present' ? 1 : 0.45} />
            ))}
            {(z.cells ?? []).map((c) => c.text ? <SkText key={c.index} r={c} text={c.text} size={10} /> : null)}
            {!z.cells && z.text ? (
              <SkText r={z.rect} text={z.text} size={z.response_type === 'short_text' ? 11 : 9}
                align={z.response_type === 'short_text' ? 'center' : 'left'} />
            ) : null}
          </g>
        ))}
      </svg>
      {sk.zones.map((z) => {
        const label = labels.get(z.response_id) ?? `Ex. ${z.sequence}`
        return (
          <Tooltip key={z.response_id} openDelay={350} withArrow label={`${label} · cliquer pour vérifier ou corriger`}>
            <button type="button" className="mp-refine-zone" aria-label={`${label.replace('Ex.', 'Exercice')}, squelette`}
              onClick={() => onPick(z.response_id)}
              data-selected={z.response_id === selectedId || undefined}
              data-edited={changed.has(z.response_id) || z.teacher || undefined}
              style={{ position: 'absolute', left: `${(z.rect.x - 3) / sk.width * 100}%`,
                top: `${(z.rect.y - 3) / sk.height * 100}%`,
                width: `${(z.rect.w + 6) / sk.width * 100}%`, height: `${(z.rect.h + 6) / sk.height * 100}%` }} />
          </Tooltip>
        )
      })}
      {!sk.exact && (
        <Badge size="xs" color="gray" variant="light" style={{ position: 'absolute', bottom: 8, left: 8 }}>
          contours approximatifs (sujet imprimé introuvable)
        </Badge>
      )}
    </Box>
  )
}

// survol / sélection des zones cliquables (pas de :hover en style inline)
const ZONE_CSS = `
.mp-refine-zone { padding: 0; margin: 0; cursor: pointer; border-radius: 6px;
  background: transparent; border: 2px solid transparent; transition: background .12s, border-color .12s; }
.mp-refine-zone:hover { border-color: var(--mantine-color-indigo-4); background: rgba(76, 110, 245, .06); }
.mp-refine-zone[data-edited] { border: 2px dashed var(--mantine-color-orange-5); }
.mp-refine-zone[data-selected] { border: 3px solid var(--mantine-color-indigo-6); background: rgba(76, 110, 245, .08); }
.mp-refine-zone:focus-visible { outline: 2px solid var(--mantine-color-indigo-6); outline-offset: 2px; }
`

// --------------------------------------------------------------- éditeur

function sameAnswer(a: Answer, b: Answer) {
  return JSON.stringify(a) === JSON.stringify(b)
}

function CreditMark({ credit }: { credit: number | null }) {
  if (credit == null) return null
  if (credit >= 1) return <Check size={15} color="var(--mantine-color-green-7)" />
  if (credit > 0) return <Text size="xs" fw={700} c="orange">½</Text>
  return <X size={15} color="var(--mantine-color-red-7)" />
}

function AnswerEditor({ detail, answer, onChange, onSubmit }: {
  detail: Detail; answer: Answer; onChange: (a: Answer) => void; onSubmit: () => void
}) {
  // note fixée à la main (points, question annulée) : les verdicts par case
  // ne disent plus rien de la note, on ne les montre pas
  const manualScore = detail.reason_code.startsWith('teacher_set')
    || detail.reason_code === 'teacher_cancel_item'
  const submitOnEnter = (e: ReactKeyboardEvent) => {
    if (e.key === 'Enter') { e.preventDefault(); onSubmit() }
  }

  if (detail.edit_kind === 'qcm') {
    const chosen = new Set((answer.selected_choices ?? []) as number[])
    const correct = new Set(detail.expected.correct ?? [])
    const double = correct.size === 1 && chosen.size > 1
    return (
      <Stack gap={8}>
        <Text size="xs" c="dimmed">Cochez TOUT ce que l’élève a coché, double coche comprise.</Text>
        {detail.choices.map((choice, i) => (
          <Group key={i} gap="xs" wrap="nowrap" align="flex-start">
            <Checkbox checked={chosen.has(i)} mt={2}
              onChange={() => {
                const next = new Set(chosen)
                if (next.has(i)) next.delete(i)
                else next.add(i)
                onChange({ selected_choices: [...next].sort((a, b) => a - b) })
              }}
              label={<MathText text={choice} />} styles={{ body: { alignItems: 'flex-start' } }} />
            {correct.has(i) && <Badge size="xs" color="green" variant="light" style={{ flexShrink: 0 }}>attendu</Badge>}
          </Group>
        ))}
        {double && <Badge size="sm" color="orange" variant="light" w="fit-content">double coche : comptée fausse</Badge>}
      </Stack>
    )
  }

  if (detail.edit_kind === 'grid' && detail.grid) {
    const grid = detail.grid
    const sel = answer.selected_choices ?? []
    const colsOf = (v: GridRow | undefined): number[] =>
      Array.isArray(v) ? v : (v === undefined || v < 0 ? [] : [v])
    // une case se coche ou se décoche ; deux cases sur une ligne = double coche
    const toggle = (ri: number, col: number) => {
      const next: GridRow[] = [...sel]
      while (next.length < grid.rows.length) next.push(-1)
      const cur = colsOf(next[ri])
      const cols = cur.includes(col) ? cur.filter((c) => c !== col) : [...cur, col].sort((a, b) => a - b)
      next[ri] = cols.length === 0 ? -1 : cols.length === 1 ? cols[0] : cols
      onChange({ selected_choices: next })
    }
    const doubles = sel.filter((v) => Array.isArray(v)).length
    return (
      <Stack gap={6}>
      <Text size="xs" c="dimmed">Cochez ce que l’élève a coché : deux cases sur une ligne = double coche (ligne fausse).</Text>
      <Table withRowBorders verticalSpacing={4} horizontalSpacing={6} fz="sm">
        <Table.Thead>
          <Table.Tr>
            <Table.Th />
            {grid.cols.map((c, ci) => <Table.Th key={ci} ta="center"><MathText text={c} /></Table.Th>)}
          </Table.Tr>
        </Table.Thead>
        <Table.Tbody>
          {grid.rows.map((label, ri) => (
            <Table.Tr key={ri}>
              <Table.Td><MathText text={label} /></Table.Td>
              {grid.cols.map((_, ci) => (
                <Table.Td key={ci} ta="center" style={grid.correct[ri] === ci
                  ? { background: 'var(--mantine-color-green-light)' } : undefined}>
                  <Checkbox checked={colsOf(sel[ri]).includes(ci)} onChange={() => toggle(ri, ci)}
                    color={Array.isArray(sel[ri]) ? 'orange' : undefined}
                    aria-label={`Ligne ${ri + 1}, colonne ${ci + 1}`}
                    styles={{ body: { justifyContent: 'center' } }} />
                </Table.Td>
              ))}
            </Table.Tr>
          ))}
        </Table.Tbody>
      </Table>
      {doubles > 0 && <Badge size="sm" color="orange" variant="light" w="fit-content">
        {count(doubles, 'ligne(s) doublement cochée(s)')}</Badge>}
      </Stack>
    )
  }

  if (detail.edit_kind === 'matching' && detail.matching) {
    const m = detail.matching
    const pairs = answer.selected_pairs ?? []
    const linked = (li: number, ri: number) => pairs.some((p) => p[0] === li && p[1] === ri)
    const isExpected = (li: number, ri: number) => m.pairs.some((p) => p[0] === li && p[1] === ri)
    // chaque trait se pose ou s'enlève seul, comme l'élève l'a tracé : un point peut
    // porter plusieurs traits (liaisons en trop), la note les partage
    const link = (li: number, ri: number) => {
      onChange({ selected_pairs: linked(li, ri)
        ? pairs.filter((p) => !(p[0] === li && p[1] === ri))
        : [...pairs, [li, ri]].sort((a, b) => a[0] - b[0] || a[1] - b[1]) })
    }
    const degree = (side: 0 | 1, i: number) => pairs.filter((p) => p[side] === i).length
    const extra = m.left.some((_, li) => degree(0, li) > 1) || m.right.some((_, ri) => degree(1, ri) > 1)
    return (
      <Stack gap={10}>
        {m.left.map((label, li) => (
          <div key={li}>
            <Text size="sm" fw={600} mb={4}><MathText text={label} /></Text>
            <Group gap={6}>
              {m.right.map((r, ri) => (
                <Button key={ri} size="compact-sm" radius="xl"
                  variant={linked(li, ri) ? 'filled' : 'default'}
                  color={linked(li, ri) ? (degree(0, li) > 1 || degree(1, ri) > 1 ? 'orange' : 'indigo') : undefined}
                  style={isExpected(li, ri)
                    ? { boxShadow: '0 0 0 2px var(--mantine-color-green-5)' } : undefined}
                  onClick={() => link(li, ri)}>
                  <MathAnswer text={r} />
                </Button>
              ))}
            </Group>
          </div>
        ))}
        {extra && <Badge size="sm" color="orange" variant="light" w="fit-content">liaisons en trop : le point se partage</Badge>}
        <Text size="xs" c="dimmed">Contour vert = liaison attendue. Plusieurs traits par point possibles, comme sur la copie.</Text>
      </Stack>
    )
  }

  if (detail.edit_kind === 'cells') {
    const cells = answer.cells ?? []
    return (
      <Stack gap={8}>
        {detail.cells.map((c, i) => (
          <div key={i}>
            <Group justify="space-between" gap={6} mb={2} wrap="nowrap">
              <Text size="xs" fw={600} lineClamp={1}><MathText text={c.label} /></Text>
              <Group gap={4} wrap="nowrap">
                <Text size="xs" c="dimmed">attendu</Text>
                <Text size="xs" fw={600}><MathAnswer text={c.expected_display} /></Text>
                {!manualScore && <CreditMark credit={c.teacher_credit ?? c.auto_credit} />}
              </Group>
            </Group>
            <TextInput size="sm" value={cells[i] ?? ''} onKeyDown={submitOnEnter}
              placeholder="case vide"
              rightSection={cells[i]?.trim() ? (
                <Box fz="xs" pr={6} style={{ whiteSpace: 'nowrap' }}><MathAnswer text={cells[i]} /></Box>
              ) : null}
              rightSectionWidth="auto"
              onChange={(e) => {
                const next = [...cells]
                next[i] = e.currentTarget.value
                onChange({ cells: next })
              }} />
          </div>
        ))}
      </Stack>
    )
  }

  if (detail.edit_kind === 'text') {
    return (
      <Stack gap={6}>
        <Group gap={6}>
          <Text size="xs" c="dimmed">Réponse attendue</Text>
          <Text size="sm" fw={700}><MathAnswer text={detail.expected_display} /></Text>
        </Group>
        <TextInput value={answer.text ?? ''} onKeyDown={submitOnEnter} placeholder="réponse vide"
          onChange={(e) => onChange({ text: e.currentTarget.value })} />
        {answer.text?.trim() && (
          <Box fz="lg"><MathAnswer text={answer.text} /></Box>
        )}
      </Stack>
    )
  }

  // raisonnement rédigé, tracé : seule la note se modifie
  return (
    <Stack gap={6}>
      <Text size="xs" c="dimmed" fw={600} tt="uppercase">Lecture de la copie</Text>
      <Box fz="sm"><MathAnswer text={detail.ocr_latex || detail.ocr_text}
        fallback="Aucune lecture (tracé ou réponse illisible)" /></Box>
      {(detail.expected_display || detail.correction) && (
        <>
          <Text size="xs" c="dimmed" fw={600} tt="uppercase" mt={4}>Corrigé</Text>
          <ScrollArea.Autosize mah={160}>
            <Box fz="sm"><MathText text={detail.expected_display || detail.correction} /></Box>
          </ScrollArea.Autosize>
        </>
      )}
    </Stack>
  )
}

function ResponsePanel({ responseId, label, onBack, onApplied, review = false }: {
  responseId: string; label?: string; onBack: () => void
  onApplied: (r: ApplyResult, responseId: string) => void
  // avant la correction : on corrige la LECTURE, aucune note n'existe encore
  review?: boolean
}) {
  const base = review ? '/api/scans/review/responses' : '/api/scans/refine/responses'
  const [detail, setDetail] = useState<Detail | null>(null)
  const [answer, setAnswer] = useState<Answer>({})
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [feedback, setFeedback] = useState<{ uncertain: boolean; reason: string; flag?: ReadingFlag | null } | null>(null)
  // la machine a-t-elle MAL LU la copie ? (décoché : le professeur change d'avis sur la note)
  const [readingError, setReadingError] = useState(true)
  const [points, setPoints] = useState<number | ''>('')
  const [showPoints, setShowPoints] = useState(false)
  const [feedbackText, setFeedbackText] = useState('')

  const load = useCallback(async () => {
    const d = await api.get<Detail>(`${base}/${responseId}`)
    setDetail(d)
    setAnswer(d.answer)
    setPoints(d.current_points)
    setFeedbackText(d.feedback_text ?? '')
    return d
  }, [responseId, base])

  useEffect(() => {
    let alive = true
    setDetail(null); setError(null); setFeedback(null); setShowPoints(false); setReadingError(true)
    load().catch((e) => { if (alive) setError((e as Error).message) })
    return () => { alive = false }
  }, [load])

  const dirty = !!detail && !sameAnswer(answer, detail.answer)

  async function submit(kind: 'answer' | 'points', value?: number) {
    if (!detail || busy) return
    if (kind === 'answer' && !dirty) return
    setBusy(true); setError(null)
    try {
      const r = kind === 'answer'
        ? await api.post<ApplyResult>(`${base}/${responseId}/answer`, { ...answer, reading_error: readingError })
        : await api.post<ApplyResult>(`${base}/${responseId}/points`, { points: value })
      onApplied(r, responseId)
      setFeedback({ uncertain: r.uncertain, reason: r.reason, flag: r.reading_flag })
      if (r.uncertain) setShowPoints(true)
      await load()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  async function submitFeedback() {
    if (!detail || busy) return
    setBusy(true); setError(null)
    try {
      const r = await api.post<ApplyResult>(`${base}/${responseId}/feedback`, { feedback: feedbackText })
      onApplied(r, responseId)
      await load()
    } catch (e) { setError((e as Error).message) }
    finally { setBusy(false) }
  }

  // Ctrl/Cmd + Entrée applique depuis n'importe où dans le panneau
  const onKeyDown = (e: ReactKeyboardEvent) => {
    if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); submit('answer') }
  }

  if (error && !detail) return (
    <Stack>
      <Button variant="subtle" size="xs" leftSection={<ArrowLeft size={14} />} onClick={onBack} w="fit-content">
        Tous les exercices
      </Button>
      <Alert color="red" variant="light">{error}</Alert>
    </Stack>
  )
  if (!detail) return <Center py="xl"><Loader size="sm" /></Center>

  const bareme = detail.bareme_points
  const color = scoreColor(detail.current_points, bareme)
  const pointsOnly = detail.edit_kind === 'points'
  return (
    <Stack gap="sm" onKeyDown={onKeyDown}>
      <Group justify="space-between" wrap="nowrap">
        <Button variant="subtle" size="xs" px={4} leftSection={<ArrowLeft size={14} />} onClick={onBack}>
          Tous les exercices
        </Button>
        <Kbd size="xs">Échap</Kbd>
      </Group>
      <Group justify="space-between" wrap="nowrap">
        <Group gap={6} wrap="nowrap">
          <Badge variant="filled" color="indigo">{label ?? detail.group_label}</Badge>
          <Text size="xs" c="dimmed">{TYPE_LABELS[detail.response_type] ?? detail.response_type}</Text>
        </Group>
        {review ? (
          <Badge size="lg" variant="light" color="gray">pas encore notée</Badge>
        ) : (
          <Badge size="lg" variant="light" color={detail.cancelled ? 'gray' : color}>
            {detail.cancelled ? 'annulée' : `${fmtPts(detail.current_points)} / ${fmtPts(bareme)}`}
          </Badge>
        )}
      </Group>

      {!pointsOnly && (
        <Text size="xs" c="dimmed">
          {review
            ? "Vérifiez ce que la lecture a vu et corrigez-le tel que l’élève l’a écrit : c’est ce qui partira en correction."
            : "Corrigez la réponse telle que l’élève l’a écrite : la note est recalculée automatiquement."}
        </Text>
      )}
      {review && pointsOnly && (
        <Alert color="gray" variant="light" p="xs">
          <Text size="xs">Cette réponse se note en points : elle sera notée par la correction, puis ajustable dans Affiner.</Text>
        </Alert>
      )}
      <AnswerEditor detail={detail} answer={answer} onChange={setAnswer}
        onSubmit={() => submit('answer')} />

      {!pointsOnly && dirty && (
        <Checkbox size="xs" checked={readingError} onChange={(e) => setReadingError(e.currentTarget.checked)}
          label="Erreur de lecture : la machine a mal lu la copie"
          description={readingError
            ? 'Remontée au journal de revue ; une lecture sûre d’elle sera comptée faux positif.'
            : 'Non remontée : l’élève avait bien écrit ce qui a été lu.'} />
      )}
      {!pointsOnly && (
        <Group justify="space-between">
          <Button variant="subtle" color="gray" size="xs" disabled={!dirty || busy}
            onClick={() => setAnswer(detail.answer)}>
            Annuler
          </Button>
          <Button size="sm" disabled={!dirty} loading={busy} leftSection={<Check size={15} />}
            onClick={() => submit('answer')}>
            Appliquer <Kbd ml={8} size="xs">Entrée</Kbd>
          </Button>
        </Group>
      )}

      {feedback && !busy && (
        feedback.uncertain ? (
          <Alert color="orange" variant="light" p="xs">
            <Text size="xs">
              Le moteur ne reconnaît pas cette réponse comme juste ({feedback.reason}) :
              elle compte faux. Si elle est correcte, attribuez les points ci-dessous.
            </Text>
          </Alert>
        ) : (
          <Text size="xs" c="var(--mp-text-green)" fw={600}>
            {review ? '✓ Lecture corrigée — enregistrée dans le journal de revue'
              : `✓ Note recalculée : ${fmtPts(detail.current_points)} / ${fmtPts(bareme)}`}
          </Text>
        )
      )}
      {feedback?.flag?.reading_error && !busy && (
        <Alert color={feedback.flag.false_positive ? 'red' : 'yellow'} variant="light" p="xs">
          <Text size="xs">
            {feedback.flag.false_positive
              ? `Faux positif remonté : la lecture (${feedback.flag.prior_provider ?? '?'}) était sûre à ${Math.round((feedback.flag.prior_confidence ?? 0) * 100)} % et pourtant fausse.`
              : 'Erreur de lecture remontée au journal de revue.'}
          </Text>
        </Alert>
      )}
      {error && <Alert color="red" variant="light" p="xs"><Text size="xs">{error}</Text></Alert>}

      {!review && <>
        <Divider />
        <FeedbackEditor options={detail.feedback_options ?? []} value={feedbackText} onChange={setFeedbackText} />
        <Button size="sm" variant="light" w="fit-content" loading={busy}
          disabled={feedbackText === (detail.feedback_text ?? '')} onClick={submitFeedback}>Enregistrer la micro-correction</Button>
      </>}

      {!review && <Divider />}
      {review ? null : pointsOnly || showPoints ? (
        <Stack gap={6}>
          <Text size="xs" c="dimmed" fw={600} tt="uppercase">Points attribués</Text>
          <Group gap={6}>
            {[0, 0.5, 1].map((r) => (
              <Button key={r} size="compact-sm" variant="light" disabled={busy}
                color={r === 0 ? 'red' : r === 1 ? 'green' : 'orange'}
                onClick={() => submit('points', r * bareme)}>
                {r === 0 ? '0' : r === 1 ? `Tout (${fmtPts(bareme)})` : fmtPts(bareme / 2)}
              </Button>
            ))}
          </Group>
          <Group gap={6} wrap="nowrap">
            <NumberInput size="sm" w={110} min={0} max={bareme} step={0.25} decimalScale={3}
              decimalSeparator="," value={points} disabled={busy}
              onChange={(v) => setPoints(v === '' ? '' : Number(v))}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && points !== '') { e.preventDefault(); submit('points', Number(points)) }
              }} />
            <Text size="sm" c="dimmed">/ {fmtPts(bareme)}</Text>
            <Button size="sm" variant="light" disabled={points === '' || busy}
              onClick={() => submit('points', Number(points))}>
              Attribuer
            </Button>
          </Group>
        </Stack>
      ) : (
        <Button variant="subtle" color="gray" size="xs" w="fit-content" onClick={() => setShowPoints(true)}>
          Ajuster les points à la main…
        </Button>
      )}
    </Stack>
  )
}

// --------------------------------------------------------------- modale

/** Visionneuse de copies, une page à la fois, avec son squelette à droite.
 *  - `review`  : vérification AVANT la correction (scan seul, lectures modifiables,
 *                puis « Lancer la correction ») ;
 *  - `refine`  : « Affiner la correction » (copie scannée + overlay, réponses modifiables) ;
 *  - `overlay` : aperçu avant impression des overlays (copie scannée + overlay), lecture seule ;
 *  - `subject` : aperçu avant impression du sujet (pages de chaque copie), lecture seule. */
export default function RefineCorrectionModal({
  batchId, assessmentId, mode = 'refine', opened, onClose, wave, onLaunched,
}: {
  batchId?: string | null; assessmentId?: string | null
  mode?: 'refine' | 'overlay' | 'subject' | 'review'
  opened: boolean; onClose: () => void
  // mode review : la correction a été lancée depuis la fenêtre
  onLaunched?: () => void
  // lot de scan à relire (0 = lot principal, N = lot déposé après) ; absent = tout le sujet
  wave?: number
}) {
  const readOnly = mode !== 'refine' && mode !== 'review'
  const review = mode === 'review'
  const sourceId = mode === 'subject' ? assessmentId : batchId
  const [overview, setOverview] = useState<Overview | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [idx, setIdx] = useState(0)
  const [pageIdx, setPageIdx] = useState(0)
  const [remainingOcr, setRemainingOcr] = useState(0)
  const [readingErrors, setReadingErrors] = useState<ReadingErrors | null>(null)
  const [launching, setLaunching] = useState(false)
  const [selected, setSelected] = useState<string | null>(null)
  const [zoom, setZoom] = useState(1)
  const [status, setStatus] = useState<RefineStatus>({ stale: false, rebuilding: false, error: null, overlay_printed: false })
  const [changed, setChanged] = useState<Set<string>>(new Set())
  const [regenerating, setRegenerating] = useState(false)
  // mode subject : impression de pages choisies (jamais le lot entier, qui marque le sujet imprimé)
  const [printOpen, setPrintOpen] = useState(false)
  const [printScope, setPrintScope] = useState<'page' | 'copy' | 'several'>('copy')
  const [printCopies, setPrintCopies] = useState<Set<string>>(new Set())
  const [subjectDuplex, setSubjectDuplex] = useState(false)
  // mode overlay : réimprimer la copie d'UN élève (feuille sortie abîmée de l'imprimante)
  const [copyPrintOpen, setCopyPrintOpen] = useState(false)
  const [copyPrintMode, setCopyPrintMode] = useState<'scan' | 'overlay'>('scan')
  const [closing, setClosing] = useState(false)
  const [confirmClose, setConfirmClose] = useState(false)
  const [viewErrors, setViewErrors] = useState<Record<string, string>>({})
  const [, rerender] = useReducer((x: number) => x + 1, 0)

  const views = useRef(new Map<string, CopyView>())
  const viewRequests = useRef(new Map<string, Promise<CopyView>>())
  // page_id -> dernière image prête (affichée pendant le rendu de la suivante)
  const lastShown = useRef(new Map<string, { key: string; url: string }>())
  const loader = useRef<PreviewLoader | null>(null)
  const searchRef = useRef<HTMLInputElement>(null)
  const { ref: viewerRef, width: viewerW, height: viewerH } = useElementSize()
  const { ref: bodyRef, width: bodyW, height: bodyH } = useElementSize()

  // (ré)ouverture : état neuf, cache d'aperçus neuf
  useEffect(() => {
    if (!opened || !sourceId) return
    const l = new PreviewLoader(rerender)
    loader.current = l
    views.current = new Map()
    viewRequests.current = new Map()
    lastShown.current = new Map()
    setOverview(null); setLoadError(null); setIdx(0); setPageIdx(0); setSelected(null)
    setChanged(new Set()); setViewErrors({}); setConfirmClose(false); setZoom(1)
    if (mode === 'subject') {
      api.get<{ copy_id: string; student: string; pages: number; page_offset: number }[]>(
        `/api/assessments/${sourceId}/preview`)
        .then((rows) => setOverview({
          batch_id: '', assessment_id: sourceId, title: '', stale: false, rebuilding: false,
          error: null, overlay_printed: false,
          copies: rows.map((r) => ({
            copy_id: r.copy_id, student: r.student, note: null, points: null,
            subject: { pages: r.pages, offset: r.page_offset },
          })),
        }))
        .catch((e) => setLoadError((e as Error).message))
    } else {
      api.get<Overview & { remaining_ocr?: number }>(
        `/api/scans/batches/${sourceId}/${review ? 'review' : 'refine'}${wave === undefined ? '' : `?wave=${wave}`}`)
        .then((o) => {
          setOverview({ ...o, stale: o.stale ?? false, rebuilding: o.rebuilding ?? false,
            error: o.error ?? null, overlay_printed: o.overlay_printed ?? false })
          setRemainingOcr(o.remaining_ocr ?? 0)
          setReadingErrors(o.reading_errors ?? null)
          setStatus({ stale: o.stale, rebuilding: o.rebuilding, error: o.error, overlay_printed: o.overlay_printed })
        })
        .catch((e) => setLoadError((e as Error).message))
    }
    return () => { l.dispose(); if (loader.current === l) loader.current = null }
  }, [opened, sourceId, wave, mode])

  const ensureView = useCallback((copyId: string): Promise<CopyView> => {
    const have = views.current.get(copyId)
    if (have) return Promise.resolve(have)
    let req = viewRequests.current.get(copyId)
    if (!req && mode === 'subject') {
      // pages du sujet : connues d'avance, rien à charger
      const e = overview?.copies.find((c) => c.copy_id === copyId)
      if (!e?.subject) return Promise.reject(new Error('Copie inconnue'))
      const v: CopyView = {
        copy_id: copyId, student: e.student, note: null, points: null,
        pages: Array.from({ length: e.subject.pages }, (_, k) => ({
          page_id: `${copyId}:${k}`, index: k, page_no: k + 1, version: '1', has_scan: true, zones: [],
          src: `/api/assessments/${assessmentId}/pages/${e.subject!.offset + k}/preview`,
        })),
      }
      views.current.set(copyId, v)
      rerender()
      return Promise.resolve(v)
    }
    if (!req) {
      req = api.get<CopyView>(`/api/scans/${review ? 'review' : 'refine'}/copies/${copyId}`)
        .then((raw) => {
          // lecture seule : pas de zones cliquables sur les pages
          const v = readOnly ? { ...raw, pages: raw.pages.map((p) => ({ ...p, zones: [] })) } : raw

          views.current.set(copyId, v)
          setViewErrors((m) => { const { [copyId]: _, ...rest } = m; return rest })
          rerender()
          return v
        })
        .catch((e) => {
          setViewErrors((m) => ({ ...m, [copyId]: (e as Error).message }))
          throw e
        })
        .finally(() => viewRequests.current.delete(copyId))
      viewRequests.current.set(copyId, req)
    }
    return req
  }, [mode, overview, assessmentId, readOnly, review])

  const copies = overview?.copies ?? []
  const entry = copies[idx] ?? null
  const view = entry ? views.current.get(entry.copy_id) ?? null : null
  const pages = view?.pages ?? []
  // une page à la fois, son squelette à côté (plus de recto-verso côte à côte)
  const step = 1
  const firstShown = Math.min(pageIdx, Math.max(0, pages.length - 1))
  const shownPages = pages.slice(firstShown, firstShown + 1)
  // index globaux dans subject_batch.pdf, ceux que le serveur attend
  const printPages = useMemo(() => {
    if (printScope === 'page') {
      return entry?.subject ? [entry.subject.offset + firstShown] : []
    }
    const ids = printScope === 'copy' ? new Set(entry ? [entry.copy_id] : []) : printCopies
    return copies.filter((c) => c.subject && ids.has(c.copy_id))
      .flatMap((c) => Array.from({ length: c.subject!.pages }, (_, k) => c.subject!.offset + k))
  }, [printScope, printCopies, copies, entry, firstShown])
  const withSkeleton = !!shownPages[0]?.skeleton

  // Copie courante d'abord (images en tête de file), puis les voisines dans
  // l'ordre où le professeur va probablement aller : suivante, précédente…
  useEffect(() => {
    if (!opened || !copies.length) return
    let cancelled = false
    const order = [idx, idx + 1, idx - 1, idx + 2, idx + 3].filter((i) => i >= 0 && i < copies.length)
    const wanted = new Set<string>()
    ;(async () => {
      for (const [rank, i] of order.entries()) {
        try {
          const v = await ensureView(copies[i].copy_id)
          if (cancelled) return
          const keys = new Set<string>()
          for (const p of v.pages) {
            wanted.add(previewKey(p)); keys.add(previewKey(p))
            loader.current?.load(previewKey(p), previewSrc(v.copy_id, p), rank === 0).catch(() => {})
          }
          if (rank === 0) {
            for (const p of v.pages) {
              const shown = lastShown.current.get(p.page_id)
              if (shown) keys.add(shown.key)
            }
            loader.current?.protect(keys)
          }
        } catch { /* erreur affichée pour la copie courante */ }
      }
      if (!cancelled) loader.current?.prune(wanted)
    })()
    return () => { cancelled = true }
    // `view` : nouvelles versions de page après une modification
  }, [opened, copies, idx, ensureView, view])

  // image affichée : la version courante dès qu'elle est prête, sinon la
  // précédente de la même page (après une modification) avec un indicateur
  function imageFor(p: CopyPage): { src?: string; stale: boolean } {
    const key = previewKey(p)
    const ready = loader.current?.get(key)
    if (ready) {
      lastShown.current.set(p.page_id, { key, url: ready })
      return { src: ready, stale: false }
    }
    const shown = lastShown.current.get(p.page_id)
    return { src: shown && loader.current?.has(shown.key) ? shown.url : undefined, stale: true }
  }

  const goTo = useCallback((i: number) => {
    if (!copies.length) return
    const next = Math.max(0, Math.min(copies.length - 1, i))
    setIdx(next); setPageIdx(0); setSelected(null)
  }, [copies.length])

  function pickZone(responseId: string) {
    const p = pages.findIndex((pg) => pg.zones.some((z) => z.response_id === responseId))
    if (p >= 0 && (p < firstShown || p >= firstShown + step)) setPageIdx(p)
    setSelected(responseId)
  }

  function onApplied(r: ApplyResult, responseId: string) {
    if (r.remaining_ocr !== undefined) setRemainingOcr(r.remaining_ocr)
    if (r.reading_errors) setReadingErrors(r.reading_errors)
    if (!review) setStatus({ stale: r.stale, rebuilding: r.rebuilding, error: r.error, overlay_printed: r.overlay_printed })
    setChanged((s) => new Set(s).add(responseId))
    if (r.copy) {
      const fresh = r.copy
      views.current.set(fresh.copy_id, fresh)
      setOverview((o) => o && {
        ...o, copies: o.copies.map((c) => c.copy_id === fresh.copy_id
          ? { ...c, note: fresh.note, points: fresh.points } : c),
      })
      rerender()
    }
  }

  // Régénère l'overlay du lot (tâche de fond côté serveur) et rend la main dès
  // que l'overlay IMPRIMABLE est à jour — l'aperçu PDF « copie + overlay »
  // finit de se rendre ensuite, sans faire attendre le professeur. Une
  // modification arrivée pendant le rendu relance un tour.
  const regenerate = useCallback(async (): Promise<boolean> => {
    if (!batchId) return false
    setRegenerating(true)
    try {
      for (let round = 0; round < 4; round++) {
        let st = await api.post<RefineStatus>(`/api/scans/batches/${batchId}/refine/regenerate`)
        setStatus(st)
        const deadline = Date.now() + 5 * 60_000
        while (st.stale && st.rebuilding && Date.now() < deadline) {
          await sleep(600)
          st = await api.get<RefineStatus>(`/api/scans/batches/${batchId}/refine/status`)
          setStatus(st)
        }
        if (!st.stale) {
          notifications.show({ color: 'green', message: 'Overlay régénéré — prêt à imprimer' })
          return true
        }
        if (st.rebuilding) throw new Error('La régénération continue en arrière-plan — réessayez dans un instant.')
        if (st.error) throw new Error(st.error)
        // rendu terminé mais une correction est arrivée entre-temps : nouveau tour
      }
      throw new Error("L’overlay n’a pas pu être mis à jour — réessayez.")
    } catch (e) {
      notifications.show({ color: 'red', autoClose: 8000, message: (e as Error).message })
      return false
    } finally {
      setRegenerating(false)
    }
  }, [batchId])

  // mode review : fin de la vérification, la correction démarre (comme à la fin d'OCRiser)
  async function launch() {
    if (!batchId || launching) return
    setLaunching(true)
    try {
      await api.post(`/api/scans/batches/${batchId}/ocr/complete`)
      notifications.show({ color: 'blue', message: 'Copies vérifiées — correction automatique démarrée' })
      onLaunched?.()
      onClose()
    } catch (e) {
      notifications.show({ color: 'red', autoClose: 8000, message: (e as Error).message })
    } finally {
      setLaunching(false)
    }
  }

  async function ok() {
    if (closing) return
    if (status.stale || status.rebuilding) {
      setClosing(true)
      const done = await regenerate()
      setClosing(false)
      if (!done) return
    }
    onClose()
  }

  function requestClose() {
    if (closing) return
    if (!readOnly && status.stale) setConfirmClose(true)
    else onClose()
  }

  // clavier : ←/→ élève, ↑/↓ page, / ou Ctrl+K recherche, Échap désélectionne
  useEffect(() => {
    if (!opened) return
    const h = (e: KeyboardEvent) => {
      if (confirmClose) return
      const t = e.target as HTMLElement
      const typing = t.tagName === 'TEXTAREA' || t.isContentEditable || (t.tagName === 'INPUT'
        && !['checkbox', 'radio', 'button'].includes((t as HTMLInputElement).type))
      if (e.key === 'Escape') {
        e.preventDefault()
        if (typing) t.blur()
        else if (selected) setSelected(null)
        else requestClose()
        return
      }
      if (typing) return
      if (e.key === '/' || (e.key.toLowerCase() === 'k' && (e.metaKey || e.ctrlKey))) {
        e.preventDefault(); searchRef.current?.focus(); return
      }
      if (e.key === '+' || e.key === '=') { e.preventDefault(); changeZoom(0.25); return }
      if (e.key === '-') { e.preventDefault(); changeZoom(-0.25); return }
      if (e.key === '0') { e.preventDefault(); setZoom(1); return }
      if (e.key === 'ArrowRight') { e.preventDefault(); goTo(idx + 1) }
      else if (e.key === 'ArrowLeft') { e.preventDefault(); goTo(idx - 1) }
      else if (e.key === 'ArrowDown' || e.key === 'PageDown') {
        e.preventDefault()
        if (firstShown + step < pages.length) setPageIdx(firstShown + step)
      } else if (e.key === 'ArrowUp' || e.key === 'PageUp') {
        e.preventDefault()
        if (firstShown > 0) setPageIdx(Math.max(0, firstShown - step))
      }
    }
    window.addEventListener('keydown', h)
    return () => window.removeEventListener('keydown', h)
  })

  function changeZoom(delta: number) {
    setZoom((z) => Math.max(1, Math.min(3, Math.round((z + delta) * 100) / 100)))
  }

  // la page et son squelette, ajustés à la zone d'affichage
  const n = withSkeleton ? 2 : 1
  const availW = Math.max(0, viewerW - 32 - (n - 1) * PAGE_GAP)
  const availH = Math.max(0, viewerH - 32)
  const pageH = Math.floor(Math.min(availH, (availW / n) / PAGE_RATIO) * zoom)
  const pageW = Math.floor(pageH * PAGE_RATIO)
  // le panneau de droite prend ce que les pages, ajustées à la hauteur, laissent libre
  const pagesFitW = n * Math.max(0, bodyH - 32) * PAGE_RATIO + (n - 1) * PAGE_GAP + 32
  const sidebarW = Math.round(Math.max(SIDEBAR_MIN, Math.min(SIDEBAR_MAX, bodyW - pagesFitW)))

  const searchData = useMemo(() => copies.map((c) => ({
    value: c.copy_id, label: c.note ? `${c.student} — ${c.note}` : c.student,
  })), [copies])
  const labels = useMemo(() => zoneLabels(pages), [pages])
  const allZones = useMemo(() => pages.flatMap((p) => p.zones)
    .sort((a, b) => a.sequence - b.sequence
      || (labels.get(a.response_id) ?? '').localeCompare(labels.get(b.response_id) ?? '')),
  [pages, labels])
  const currentError = entry ? viewErrors[entry.copy_id] : undefined
  const busy = closing || regenerating

  return (
    <Modal opened={opened} onClose={requestClose} fullScreen withCloseButton={false}
      closeOnEscape={false} padding={0} transitionProps={{ duration: 0 }}
      styles={{ body: { height: '100dvh', padding: 0 } }}>
      <style>{ZONE_CSS}</style>
      <Box style={{ height: '100dvh', display: 'flex', flexDirection: 'column' }}>
        {/* barre du haut : sujet, recherche, navigation, overlay */}
        <Group justify="space-between" wrap="nowrap" gap="sm" px="md" py={8}
          style={{ borderBottom: '1px solid var(--mp-border-subtle)', flexShrink: 0 }}>
          <Group gap="sm" wrap="nowrap" style={{ minWidth: 0 }}>
            <Text fw={700} style={{ whiteSpace: 'nowrap' }}>
              {mode === 'subject' ? 'Aperçu du sujet'
                : mode === 'overlay' ? 'Aperçu des copies corrigées'
                  : review ? 'Vérifier les copies avant la correction' : 'Affiner la correction'}
            </Text>
            <Text c="dimmed" lineClamp={1} size="sm">{overview?.title}</Text>
          </Group>
          <Group gap="xs" wrap="nowrap">
            <Select ref={searchRef} w={260} size="sm" searchable placeholder="Rechercher un élève…"
              leftSection={<Search size={14} />} rightSection={<Kbd size="xs">/</Kbd>}
              data={searchData} filter={studentFilter} value={entry?.copy_id ?? null}
              nothingFoundMessage="Aucun élève" maxDropdownHeight={420} allowDeselect={false}
              comboboxProps={{ zIndex: 400 }}
              // taper remplace le nom affiché ; Entrée prend le premier élève trouvé
              // (Mantine perd parfois l'option surlignée quand le filtrage suit
              // de près l'ouverture du menu : on ne dépend pas de lui). Une
              // option choisie aux flèches reste prioritaire : Mantine la valide
              // juste après ce gestionnaire.
              onFocus={(e) => e.currentTarget.select()} selectFirstOptionOnChange
              onKeyDown={(e) => {
                if (e.key !== 'Enter') return
                const words = fold(e.currentTarget.value).split(/\s+/).filter(Boolean)
                const i = searchData.findIndex((o) => words.every((w) => fold(o.label).includes(w)))
                if (i < 0) return
                e.preventDefault()
                if (i !== idx) goTo(i)
                e.currentTarget.blur()
              }}
              onChange={(v) => {
                const i = copies.findIndex((c) => c.copy_id === v)
                if (i >= 0) goTo(i)
                searchRef.current?.blur()
              }} />
            <ActionIcon variant="default" size="lg" disabled={idx <= 0} onClick={() => goTo(idx - 1)}
              aria-label="Copie précédente"><ChevronLeft size={18} /></ActionIcon>
            <Text size="sm" c="dimmed" style={{ minWidth: 56, textAlign: 'center' }}>
              {copies.length ? `${idx + 1} / ${copies.length}` : '—'}
            </Text>
            <ActionIcon variant="default" size="lg" disabled={idx >= copies.length - 1}
              onClick={() => goTo(idx + 1)} aria-label="Copie suivante"><ChevronRight size={18} /></ActionIcon>
            <Group gap={2} wrap="nowrap">
              <Tooltip label="Dézoomer ( - )">
                <ActionIcon variant="default" size="lg" disabled={zoom <= 1} onClick={() => changeZoom(-0.25)}
                  aria-label="Dézoomer"><ZoomOut size={16} /></ActionIcon>
              </Tooltip>
              <Tooltip label="Page entière ( 0 )">
                <Button variant="subtle" color="gray" size="compact-sm" px={6} onClick={() => setZoom(1)}
                  style={{ minWidth: 48 }}>{Math.round(zoom * 100)} %</Button>
              </Tooltip>
              <Tooltip label="Zoomer ( + )">
                <ActionIcon variant="default" size="lg" disabled={zoom >= 3} onClick={() => changeZoom(0.25)}
                  aria-label="Zoomer"><ZoomIn size={16} /></ActionIcon>
              </Tooltip>
            </Group>
          </Group>
          {readOnly ? (
            <Group gap="xs" wrap="nowrap">
              {mode === 'subject' && (
                <Button size="sm" variant="light" leftSection={<Printer size={14} />}
                  disabled={!entry?.subject}
                  onClick={() => {
                    setPrintCopies(new Set(entry ? [entry.copy_id] : []))
                    setPrintScope('copy')
                    api.get<{ duplex?: boolean }[]>('/api/assessments').then((rows) => {
                      const a = (rows as unknown as { id: string; duplex: boolean }[])
                        .find((r) => r.id === assessmentId)
                      setSubjectDuplex(Boolean(a?.duplex))
                    }).catch(() => {})
                    setPrintOpen(true)
                  }}>
                  Imprimer
                </Button>
              )}
              {mode === 'overlay' && (
                <Button size="sm" variant="light" leftSection={<Printer size={14} />}
                  disabled={!entry || !overview?.assessment_id}
                  onClick={() => setCopyPrintOpen(true)}>
                  Imprimer
                </Button>
              )}
              <ActionIcon variant="subtle" color="gray" size="lg" onClick={requestClose}
                aria-label="Fermer"><X size={18} /></ActionIcon>
            </Group>
          ) : review ? (
          <Group gap="xs" wrap="nowrap">
            {readingErrors && readingErrors.count > 0 && (
              <Tooltip label="Lectures corrigées et remontées au journal de revue ; faux positif = la machine était sûre d’elle et se trompait">
                <Badge color={readingErrors.false_positives ? 'red' : 'yellow'} variant="light">
                  {count(readingErrors.count, 'erreur(s) de lecture')}
                  {readingErrors.false_positives ? ` · ${count(readingErrors.false_positives, 'faux positif(s)')}` : ''}
                </Badge>
              </Tooltip>
            )}
            {remainingOcr > 0 && (
              <Badge color="orange" variant="light">{remainingOcr} lecture{remainingOcr > 1 ? 's' : ''} à faire dans OCRiser</Badge>
            )}
            <Tooltip label={remainingOcr > 0 ? 'Terminez d’abord les lectures d’OCRiser' : 'Les lectures vérifiées partent en correction'}>
              <Button size="sm" loading={launching} disabled={remainingOcr > 0} onClick={launch}>
                Lancer la correction
              </Button>
            </Tooltip>
            <ActionIcon variant="subtle" color="gray" size="lg" onClick={onClose}
              aria-label="Fermer"><X size={18} /></ActionIcon>
          </Group>
          ) : (
          <Group gap="xs" wrap="nowrap">
            {readingErrors && readingErrors.count > 0 && (
              <Tooltip label="Lectures corrigées et remontées au journal de revue ; faux positif = la machine était sûre d’elle et se trompait">
                <Badge color={readingErrors.false_positives ? 'red' : 'yellow'} variant="light">
                  {count(readingErrors.count, 'erreur(s) de lecture')}
                  {readingErrors.false_positives ? ` · ${count(readingErrors.false_positives, 'faux positif(s)')}` : ''}
                </Badge>
              </Tooltip>
            )}
            {status.stale ? (
              <Badge color="orange" variant="light">overlay à régénérer</Badge>
            ) : (
              <Badge color="green" variant="light">overlay à jour</Badge>
            )}
            <Button size="sm" variant="light" leftSection={<RefreshCw size={14} />}
              loading={regenerating && !closing} disabled={!status.stale || busy}
              onClick={() => { regenerate() }}>
              Régénérer l’overlay
            </Button>
            <Button size="sm" loading={closing} onClick={ok}>OK</Button>
            <ActionIcon variant="subtle" color="gray" size="lg" onClick={requestClose}
              aria-label="Fermer" disabled={closing}><X size={18} /></ActionIcon>
          </Group>
          )}
        </Group>

        <Box ref={bodyRef} style={{ flex: 1, minHeight: 0, display: 'flex' }}>
          {/* zone d'affichage des pages */}
          <Box ref={viewerRef} data-autofocus tabIndex={-1} style={{ flex: 1, minWidth: 0,
            position: 'relative', outline: 'none',
            background: 'var(--mp-surface-sunken)', display: 'flex', alignItems: 'center',
            justifyContent: 'center', gap: PAGE_GAP, padding: 16, overflow: zoom > 1 ? 'auto' : 'hidden' }}>
            {loadError ? (
              <Alert color="red" variant="light" maw={480}>{loadError}</Alert>
            ) : !overview ? (
              <Loader />
            ) : !copies.length ? (
              <Text c="dimmed">Aucune copie scannée à affiner dans ce lot.</Text>
            ) : currentError && !view ? (
              <Stack align="center">
                <Alert color="red" variant="light" maw={480}>{currentError}</Alert>
                <Button size="xs" variant="light" onClick={() => entry && ensureView(entry.copy_id).catch(() => {})}>
                  Réessayer
                </Button>
              </Stack>
            ) : !view ? (
              <Loader />
            ) : !pages.length ? (
              <Text c="dimmed">Aucune page corrigée pour cette copie.</Text>
            ) : pageH > 0 && (
              // margin:auto centre les pages sans rogner leur début quand le zoom déborde
              <Box style={{ display: 'flex', gap: PAGE_GAP, margin: 'auto', flexShrink: 0 }}>
                {shownPages.map((p) => {
                  const img = imageFor(p)
                  return [
                    <PageView key={p.page_id} page={p} src={img.src} stale={img.stale}
                      width={pageW} height={pageH} selectedId={selected} changed={changed}
                      labels={labels} onPick={pickZone} />,
                    p.skeleton ? (
                      <SkeletonView key={`${p.page_id}:sk`} sk={p.skeleton} width={pageW} height={pageH}
                        selectedId={selected} changed={changed} labels={labels} onPick={pickZone} />
                    ) : null,
                  ]
                })}
              </Box>
            )}
            {pages.length > step && (
              <Group gap={4} style={{ position: 'absolute', bottom: 10, left: '50%',
                transform: 'translateX(-50%)' }}>
                {Array.from({ length: Math.ceil(pages.length / step) }, (_, k) => (
                  <Button key={k} size="compact-xs" radius="xl"
                    variant={firstShown === k * step ? 'filled' : 'default'}
                    onClick={() => setPageIdx(k * step)}>
                    {`Page ${k + 1}`}
                  </Button>
                ))}
              </Group>
            )}
          </Box>

          {/* panneau : la copie, ses exercices, l'éditeur de la réponse choisie */}
          <Box style={{ width: sidebarW, flexShrink: 0, borderLeft: '1px solid var(--mp-border-subtle)',
            display: 'flex', flexDirection: 'column', minHeight: 0 }}>
            <Box px="md" pt="md" pb="sm" style={{ flexShrink: 0 }}>
              <Group justify="space-between" wrap="nowrap">
                <Text fw={700} size="lg" lineClamp={1}>{entry?.student ?? ''}</Text>
                {entry?.note && <Badge size="lg" variant="filled" color="red">{entry.note}</Badge>}
              </Group>
              {entry?.points && <Text size="xs" c="dimmed">{entry.points} points</Text>}
              {readOnly && <Text size="xs" c="dimmed">{pages.length} page{pages.length > 1 ? 's' : ''}</Text>}
            </Box>
            <Divider />
            <ScrollArea style={{ flex: 1 }} px="md" py="sm">
              {readOnly ? (
                <Stack gap={2}>
                  {copies.map((c, i) => (
                    <UnstyledButton key={c.copy_id} onClick={() => goTo(i)} px={8} py={6}
                      style={{ borderRadius: 6,
                        background: i === idx ? 'var(--mp-surface-strong)' : undefined }}>
                      <Group justify="space-between" wrap="nowrap">
                        <Text size="sm" fw={i === idx ? 700 : 400} lineClamp={1}>{c.student}</Text>
                        {c.note && <Badge size="sm" variant="light" color="red">{c.note}</Badge>}
                      </Group>
                    </UnstyledButton>
                  ))}
                </Stack>
              ) : selected ? (
                <ResponsePanel key={selected} responseId={selected} label={labels.get(selected)}
                  onBack={() => setSelected(null)} onApplied={onApplied} review={review} />
              ) : (
                <Stack gap={4}>
                  <Text size="xs" c="dimmed" mb={4}>
                    {review
                      ? 'Comparez le scan (à gauche) et ce qui partira en correction (à droite). Cliquez une réponse pour corriger sa lecture.'
                      : 'Cliquez une réponse sur la copie, sur le squelette (ou ci-dessous) pour la corriger.'}
                  </Text>
                  {allZones.map((z) => (
                    <UnstyledButton key={z.response_id} onClick={() => pickZone(z.response_id)}
                      px={8} py={6} style={{ borderRadius: 6, border: '1px solid var(--mp-border-subtle)' }}>
                      <Group justify="space-between" wrap="nowrap">
                        <Group gap={8} wrap="nowrap">
                          <Badge size="sm" variant="light" color="indigo">
                            {labels.get(z.response_id) ?? `Ex. ${z.sequence}`}
                          </Badge>
                          <Text size="sm">{TYPE_LABELS[z.response_type] ?? z.response_type}</Text>
                          {changed.has(z.response_id) && (
                            <Badge size="xs" variant="dot" color="orange">modifié</Badge>
                          )}
                        </Group>
                        {review ? null : (
                          <Text size="sm" fw={600} c={scoreColor(z.points, z.bareme)}>
                            {fmtPts(z.points)} / {fmtPts(z.bareme)}
                          </Text>
                        )}
                      </Group>
                    </UnstyledButton>
                  ))}
                  {view?.appreciation && view.appreciation.length > 0 && entry && (
                    <Box mt="md" data-testid="refine-appreciation">
                      <Text size="sm" fw={600} mb={6}>Appréciation</Text>
                      <AppreciationPreview copyId={entry.copy_id}
                        version={view.appreciation_key ?? String(view.appreciation.length)}
                        width={sidebarW - 44} />
                    </Box>
                  )}
                </Stack>
              )}
            </ScrollArea>
            <Divider />
            <Text size="xs" c="dimmed" px="md" py={8} style={{ flexShrink: 0 }}>
              <Kbd size="xs">←</Kbd> <Kbd size="xs">→</Kbd> élève · <Kbd size="xs">↑</Kbd> <Kbd size="xs">↓</Kbd> page
              · <Kbd size="xs">/</Kbd> recherche · <Kbd size="xs">+</Kbd> <Kbd size="xs">-</Kbd> zoom
            </Text>
          </Box>
        </Box>
      </Box>

      {mode === 'subject' && (
        <Modal opened={printOpen} onClose={() => setPrintOpen(false)} zIndex={400} centered
          title="Imprimer des pages du sujet" size="md">
          <Stack gap="sm">
            <Text size="sm" c="dimmed">
              Une impression partielle ne change pas l’état du sujet : seule l’impression du lot
              entier, depuis la liste des sujets, le marque « imprimé ».
            </Text>
            <Select size="sm" label="À imprimer" allowDeselect={false} value={printScope}
              comboboxProps={{ zIndex: 500 }}
              onChange={(v) => v && setPrintScope(v as 'page' | 'copy' | 'several')}
              data={[
                { value: 'page', label: `Cette page (page ${firstShown + 1} de ${entry?.student ?? ''})` },
                { value: 'copy', label: `La copie de ${entry?.student ?? ''} (${count(entry?.subject?.pages ?? 0, 'page(s)')})` },
                { value: 'several', label: 'Plusieurs copies…' },
              ]} />
            {printScope === 'several' && (
              <ScrollArea.Autosize mah={260}>
                <Stack gap={4}>
                  {copies.map((c) => (
                    <Checkbox key={c.copy_id} size="xs" label={`${c.student} (${c.subject?.pages ?? 0} p.)`}
                      checked={printCopies.has(c.copy_id)}
                      onChange={(e) => setPrintCopies((prev) => {
                        const next = new Set(prev)
                        if (e.currentTarget.checked) next.add(c.copy_id); else next.delete(c.copy_id)
                        return next
                      })} />
                  ))}
                </Stack>
              </ScrollArea.Autosize>
            )}
            <Group justify="space-between">
              <Text size="sm"><b>{printPages.length}</b> page{printPages.length > 1 ? 's' : ''}</Text>
              {assessmentId && (
                <PrintButton assessmentId={assessmentId} file="subject_batch.pdf"
                  label="Choisir l’imprimante" size="sm" assessmentDuplex={subjectDuplex}
                  pages={printPages} popoverZIndex={500} />
              )}
            </Group>
          </Stack>
        </Modal>
      )}
      {mode === 'overlay' && (
        <Modal opened={copyPrintOpen} onClose={() => setCopyPrintOpen(false)} zIndex={400} centered
          title={<Text fw={650}>Imprimer la copie de {entry?.student}</Text>} size="md">
          <Stack gap="sm">
            <Text size="sm" c="dimmed">
              Pour refaire la feuille d’un seul élève, sans toucher au suivi d’impression de l’overlay.
            </Text>
            <Radio.Group value={copyPrintMode}
              onChange={(v) => setCopyPrintMode(v as 'scan' | 'overlay')}>
              <Stack gap="xs">
                <Radio value="scan" label="Copie de l’élève et overlay (recommandé)"
                  description="La copie scannée (recalée, fond blanchi, cadres saumon conservés) avec la correction par-dessus, sur une feuille blanche." />
                <Radio value="overlay" label="Overlay uniquement"
                  description="Les marques de correction seules, à imprimer sur la feuille de l’élève." />
              </Stack>
            </Radio.Group>
            <Group justify="flex-end">
              {overview?.assessment_id && entry && (
                <PrintButton assessmentId={overview.assessment_id} file="correction_overlay.pdf"
                  label="Choisir l’imprimante" size="sm" copyId={entry.copy_id}
                  copyMode={copyPrintMode} popoverZIndex={500} />
              )}
            </Group>
          </Stack>
        </Modal>
      )}
      <Modal opened={confirmClose} onClose={() => setConfirmClose(false)} zIndex={400} centered
        title={<Text fw={650}>Overlay pas encore régénéré</Text>}>
        <Stack>
          <Text size="sm">
            Les corrections modifiées ne figurent pas encore sur l’overlay à imprimer.
            Tant qu’il n’est pas régénéré, son impression est bloquée.
          </Text>
          <Group justify="flex-end">
            <Button variant="subtle" color="gray" onClick={() => { setConfirmClose(false); onClose() }}>
              Fermer sans régénérer
            </Button>
            <Button onClick={() => { setConfirmClose(false); ok() }}>Régénérer et fermer</Button>
          </Group>
        </Stack>
      </Modal>
    </Modal>
  )
}
