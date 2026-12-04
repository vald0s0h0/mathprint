import { ActionIcon, Badge, Box, Button, Group, Paper, Select, Stack, Text, Textarea, Tooltip, UnstyledButton } from '@mantine/core'
import { notifications } from '@mantine/notifications'
import { ChevronLeft, ChevronRight, Copy, ThumbsDown, ThumbsUp } from 'lucide-react'
import { useEffect, useState, type ReactNode } from 'react'
import ExercisePrintPreview, { type PrintableExercise } from './ExercisePrintPreview'
import MathText from './MathText'

export type CatalogExercise = PrintableExercise & {
  id: string
  ref?: string
  bareme_points?: number
  estimated_seconds?: number
  preference?: 'like' | 'dislike' | null
  tags?: string[]
  family_id?: string
  raw?: Record<string, any> | null
  raw_ocr?: Record<string, any> | null
  status?: string
  review_notes?: string[]
  review_comment?: string
  review_cause?: ReviewCause | null
  review_verdict?: ReviewVerdict | null
  needs_review?: boolean
  needs_update?: boolean
  review_history?: { at: string; status: string; summary: string; actor?: string; comment?: string; reason?: string; model?: string; goldfish?: { reader?: string; flag?: boolean; notes?: string[] }; previous?: { comment?: string; notes?: string[] } }[]
}
// Jumelle d'une carte de la forge : même énoncé, autre jeu de valeurs ou autre disposition.
export type Twin = { group: string; jeu: number; disposition: number; jeux: number; dispositions: number; principal: boolean }
export type ReviewVerdict = 'like' | 'dislike'
// Cause d'un refus : elle dit quel niveau de la forge corriger, et quelle confiance retirer.
export type ReviewCause = 'fait_faux' | 'regle_matiere' | 'format_rendu' | 'consigne' | 'pedagogie'
export const REVIEW_CAUSES: { value: ReviewCause; label: string }[] = [
  { value: 'fait_faux', label: 'Fait faux ou imprécis' },
  { value: 'regle_matiere', label: 'Règle de la matière non respectée' },
  { value: 'format_rendu', label: 'Format, figure ou rendu' },
  { value: 'consigne', label: 'Consigne de la forge mal suivie' },
  { value: 'pedagogie', label: 'Pédagogie faible' },
]
export const exerciseDifficulty = (ex: CatalogExercise) => Math.max(1, Math.min(3, ex.difficulty ?? ex.level ?? 2))
export const formatPoints = (v: number) => v.toLocaleString('fr-FR', { maximumFractionDigits: 3 })

function Feedback({ grading, prefix = '' }: { grading: Record<string, any>; prefix?: string }) {
  const feedback = grading.feedback
  const messages: { label: string; text: string }[] = []
  if (feedback && typeof feedback === 'object') {
    for (const [key, label] of [['correct', 'Bonne réponse'], ['blank', 'Sans réponse'], ['fallback', 'Autre erreur']]) {
      if (feedback[key]?.text) messages.push({ label, text: feedback[key].text })
    }
    for (const [id, node] of Object.entries(feedback.options ?? {})) {
      const option = node as { text?: string }
      const index = (grading.option_ids ?? grading.right_ids ?? []).indexOf(id)
      const choice = index >= 0 ? (grading.choices ?? grading.right ?? [])[index] : null
      if (option?.text) messages.push({ label: choice ? `Réponse : ${choice}` : 'Erreur prévue', text: option.text })
    }
    for (const wrong of feedback.wrong_answers ?? []) {
      if (wrong?.text) messages.push({ label: `Réponse : ${wrong.value ?? 'incorrecte'}`, text: wrong.text })
    }
  }
  return <>
    {messages.length > 0 && <Stack gap={6}>
      {prefix && <Text size="xs" fw={650}>{prefix}</Text>}
      {messages.map((message, i) => <Box key={i}>
        <Text size="xs" c="dimmed"><MathText text={message.label} /></Text>
        <MathText text={message.text} size="sm" />
      </Box>)}
    </Stack>}
    {(grading.parts ?? []).map((part: any, i: number) => <Feedback key={i} grading={part.grading ?? {}} prefix={`Question ${i + 1}`} />)}
  </>
}

function hasFeedback(grading: Record<string, any>): boolean {
  return !!grading.feedback || (grading.parts ?? []).some((part: any) => hasFeedback(part.grading ?? {}))
}
function routes(ex: CatalogExercise): string[] {
  const route = (rtype: string, grading: Record<string, any>): string[] => {
    if (rtype === 'composite') return (grading.parts ?? ex.expected?.parts ?? []).flatMap((p: any) => route(p.response_type, p.grading ?? {}))
    const value = grading.route
    if (value) return [({ cv: 'CV', ocr_llm: 'CV+LLM', cv_llm: 'CV+LLM', llm: 'LLM', geo: 'CV' } as Record<string, string>)[value] ?? value]
    if (['qcm_single', 'qcm_multiple', 'checkbox_grid', 'matching'].includes(rtype)) return ['CV']
    if (['short_text', 'multi_blank', 'table_fill'].includes(rtype)) return ['CV+LLM']
    if (rtype === 'multiline_text') return ['LLM']
    return ['Manuelle']
  }
  const values = new Set(route(ex.response_type, ex.grading ?? {}))
  if (values.has('CV+LLM') || (values.has('CV') && values.has('LLM'))) {
    values.delete('CV'); values.delete('LLM'); values.add('CV+LLM')
  }
  return [...values]
}

/** Relecture admin : ce qu'il faut vérifier, puis l'avis. Rouge clair tant que rien n'est
 * tranché, sans rouge une fois la carte acceptée, rouge fort si elle est à reprendre. */
function ReviewPanel({ notes, verdict, comment = '', cause = null, onChange }: {
  notes: string[]; verdict?: ReviewVerdict | null; comment?: string; cause?: ReviewCause | null
  onChange: (value: ReviewVerdict | null, comment?: string, cause?: ReviewCause | null) => Promise<void>
}) {
  const [busy, setBusy] = useState(false)
  const [draft, setDraft] = useState(comment)
  useEffect(() => { setDraft(comment) }, [comment])
  const strong = verdict === 'dislike'
  const red = strong || (notes.length > 0 && verdict !== 'like')
  const lines = strong && !notes.length ? ['À reprendre'] : notes
  const choose = async (value: ReviewVerdict) => {
    setBusy(true)
    try { await onChange(verdict === value ? null : value, draft) }
    catch (error) { notifications.show({ color: 'red', message: error instanceof Error ? error.message : 'Avis non enregistré.' }) }
    finally { setBusy(false) }
  }
  const chooseCause = async (value: ReviewCause | null) => {
    setBusy(true)
    try { await onChange('dislike', draft, value) }
    catch (error) { notifications.show({ color: 'red', message: error instanceof Error ? error.message : 'Cause non enregistrée.' }) }
    finally { setBusy(false) }
  }
  const saveComment = async () => {
    setBusy(true)
    try { await onChange(verdict ?? null, draft); setDraft(draft.trim()) }
    catch (error) { notifications.show({ color: 'red', message: error instanceof Error ? error.message : 'Commentaire non enregistré.' }) }
    finally { setBusy(false) }
  }
  return <Stack gap={6}><Group data-review={strong ? 'strong' : red ? 'light' : 'none'} gap={8} mt={6} align="flex-start" wrap="nowrap"
    justify={lines.length ? 'space-between' : 'flex-end'} style={red ? {
      background: `var(--mp-review-${strong ? 'strong-' : ''}bg)`,
      border: `1px solid var(--mp-review-${strong ? 'strong-' : ''}border)`,
      borderRadius: 'var(--mantine-radius-sm)', padding: '6px 8px',
    } : undefined}>
    {lines.length > 0 && <Stack gap={4} style={{ minWidth: 0 }}>
      {lines.map((line, i) => <Box key={i} c={red ? undefined : 'dimmed'}><MathText text={line} size="xs" /></Box>)}
    </Stack>}
    <Group gap={2} wrap="nowrap" style={{ flexShrink: 0 }}>
      <Tooltip label="Rien à reprendre"><ActionIcon aria-label="Rien à reprendre" aria-pressed={verdict === 'like'} size="sm"
        disabled={busy} color="teal" variant={verdict === 'like' ? 'filled' : 'subtle'} onClick={() => choose('like')}><ThumbsUp size={14} /></ActionIcon></Tooltip>
      <Tooltip label="À reprendre"><ActionIcon aria-label="À reprendre" aria-pressed={strong} size="sm"
        disabled={busy} color="red" variant={strong ? 'filled' : 'subtle'} onClick={() => choose('dislike')}><ThumbsDown size={14} /></ActionIcon></Tooltip>
    </Group>
  </Group>
    {strong && <Stack gap={6}>
      <Select label="Cause" placeholder="Choisir la cause du refus" data={REVIEW_CAUSES} value={cause}
        description="Elle dit quoi corriger dans la forge, et ce qui perd la confiance."
        error={cause ? undefined : 'Choisissez une cause.'} disabled={busy} allowDeselect={false}
        onChange={value => value && chooseCause(value as ReviewCause)} />
      <Textarea label="Pourquoi reprendre cet exercice ?" placeholder="Décrivez le problème et la correction souhaitée…"
        description="Ce commentaire sera transmis à l’agent avec le retour Goldfish."
        autosize minRows={2} maxLength={5000} value={draft} disabled={busy}
        onChange={event => setDraft(event.currentTarget.value)} />
      <Group justify="flex-end" gap="xs">
        <Text size="xs" c="dimmed">{draft === comment ? (comment ? 'Commentaire enregistré' : 'Aucun commentaire') : 'Modifications non enregistrées'}</Text>
        <Button size="compact-xs" loading={busy} disabled={draft === comment} onClick={saveComment}>Enregistrer</Button>
      </Group>
    </Stack>}
  </Stack>
}

export default function ExerciseCatalogCard({ exercise: head, admin, onPreference, onReview, guides = true, caption, twins }: {
  exercise: CatalogExercise; admin?: boolean
  // les jumelles de la carte (elle comprise), à faire défiler ; avis et préférence portent sur la carte
  twins?: CatalogExercise[]
  onPreference?: (value: 'like' | 'dislike' | null) => Promise<void>
  // avis de relecture, côté admin
  onReview?: (value: ReviewVerdict | null, comment?: string, cause?: ReviewCause | null) => Promise<void>
  // encadrés d'aide affichés sur la carte (false : sujet sans guides)
  guides?: boolean
  // ligne de contexte au-dessus de la carte, quand les compétences sont mélangées
  caption?: ReactNode
}) {
  const [busy, setBusy] = useState(false)
  const [twinIndex, setTwinIndex] = useState(0)
  const family = twins && twins.length > 1 ? twins : null
  // la jumelle affichée ; l'avis, la préférence et l'historique restent ceux de la carte
  const shownTwin = family?.[Math.min(twinIndex, family.length - 1)]
  const ex = shownTwin ? { ...shownTwin, preference: head.preference, review_verdict: head.review_verdict,
    review_comment: head.review_comment, review_cause: head.review_cause, review_notes: head.review_notes, review_history: head.review_history } : head
  const twinInfo: Twin | undefined = (head.grading as Record<string, any> | undefined)?.twin
  const level = exerciseDifficulty(ex)
  const raw = ex.raw_ocr ?? ex.raw ?? {}
  const seconds = ex.estimated_seconds || raw.estimated_seconds || raw.indigo?.estimated_seconds || 0
  const displayId = ex.ref || ex.id
  const grading = ex.response_type === 'composite'
    ? { ...ex.grading, parts: ex.expected?.parts ?? ex.grading?.parts ?? [] } : ex.grading ?? {}
  const setPreference = async (value: 'like' | 'dislike') => {
    setBusy(true)
    try { await onPreference?.(ex.preference === value ? null : value) }
    catch (error) { notifications.show({ color: 'red', message: error instanceof Error ? error.message : 'Avis non enregistré.' }) }
    finally { setBusy(false) }
  }
  const copyId = async () => {
    try {
      await navigator.clipboard.writeText(displayId)
      notifications.show({ color: 'green', message: 'ID copié' })
    } catch {
      notifications.show({ color: 'red', message: 'Impossible de copier l’ID.' })
    }
  }
  return <Paper p="sm" withBorder radius="md">
    <ExercisePrintPreview exercise={ex} guides={guides} showAnswers maxWidth={null}
      beforeFrame={<>{caption}<Group gap={6} justify="space-between" wrap="nowrap" mb={3} style={{ overflowX: 'auto' }}>
        <Group gap={6} wrap="nowrap" style={{ flexShrink: 0 }}>
          <Badge size="xs" variant="light" color={['green', 'yellow', 'red'][level - 1] ?? 'gray'}>
            {['Facile', 'Moyen', 'Difficile'][level - 1] ?? 'Moyen'}
          </Badge>
          {admin && routes(ex).map(route => <Badge key={route} size="xs" variant="light" color="blue">{route}</Badge>)}
          {admin && raw.review_sample && !head.review_verdict && <Tooltip label={`À relire : ${raw.review_sample}`}>
            <Badge size="xs" variant="filled" color="orange">À relire</Badge>
          </Tooltip>}
          {twinInfo && <Tooltip label="Anti-triche : deux voisins reçoivent la même carte avec d’autres valeurs et une autre place des réponses">
            <Badge size="xs" variant="light" color="grape">
              {twinInfo.jeux} jeux{twinInfo.dispositions > 1 ? ` · ${twinInfo.dispositions} dispositions` : ''}
            </Badge>
          </Tooltip>}
          {family && shownTwin && <Group gap={2} wrap="nowrap">
            <ActionIcon size="xs" variant="subtle" aria-label="Jumelle précédente"
              onClick={() => setTwinIndex(i => (i + family.length - 1) % family.length)}><ChevronLeft size={12} /></ActionIcon>
            <Text size="xs" c="dimmed" style={{ whiteSpace: 'nowrap' }}>
              jeu {(shownTwin.grading as Record<string, any>)?.twin?.jeu}{twinInfo && twinInfo.dispositions > 1 ? `, disp. ${(shownTwin.grading as Record<string, any>)?.twin?.disposition}` : ''}
            </Text>
            <ActionIcon size="xs" variant="subtle" aria-label="Jumelle suivante"
              onClick={() => setTwinIndex(i => (i + 1) % family.length)}><ChevronRight size={12} /></ActionIcon>
          </Group>}
          <Text size="xs" c="dimmed" style={{ whiteSpace: 'nowrap' }}>{ex.bareme_points != null ? `${formatPoints(ex.bareme_points)} pt` : 'Barème —'}</Text>
        </Group>
        <Group gap={6} wrap="nowrap" style={{ flexShrink: 0 }}>
          <Tooltip label="Temps estimé pour un élève">
            <Text size="xs" c="dimmed" ta="right" style={{ whiteSpace: 'nowrap' }}>
              {seconds > 0 ? (seconds < 60 ? `${seconds} s` : `${Math.floor(seconds / 60)} min${seconds % 60 ? ` ${seconds % 60} s` : ''}`) : 'Temps —'}
            </Text>
          </Tooltip>
          {onPreference && <Group gap={2} wrap="nowrap">
            <Tooltip label="Aimer cet exercice"><ActionIcon aria-label="Aimer cet exercice" aria-pressed={ex.preference === 'like'}
              disabled={busy} color="blue" variant={ex.preference === 'like' ? 'filled' : 'subtle'} onClick={() => setPreference('like')}><ThumbsUp size={16} /></ActionIcon></Tooltip>
            <Tooltip label="Écarter cet exercice"><ActionIcon aria-label="Écarter cet exercice" aria-pressed={ex.preference === 'dislike'}
              disabled={busy} color="red" variant={ex.preference === 'dislike' ? 'filled' : 'subtle'} onClick={() => setPreference('dislike')}><ThumbsDown size={16} /></ActionIcon></Tooltip>
          </Group>}
        </Group>
      </Group></>}
      afterFrame={<>
        {admin && <Tooltip label="Cliquer pour copier l’ID">
          <UnstyledButton onClick={copyId} aria-label={`Copier l’ID ${displayId}`} mt={4} c="dimmed"
            style={{ display: 'flex', alignItems: 'center', gap: 6, maxWidth: '100%' }}>
            <Copy size={12} style={{ flexShrink: 0 }} />
            <Text component="span" size="xs" style={{ overflowWrap: 'anywhere', textAlign: 'left' }}>ID : {displayId}</Text>
          </UnstyledButton>
        </Tooltip>}
        {hasFeedback(grading) && <Box component="details" mt={6} onClick={(e: { stopPropagation: () => void }) => e.stopPropagation()}>
          <Text component="summary" size="xs" fw={600} style={{ cursor: 'pointer' }}>Micro-corrections</Text>
          <Box pt={8}><Feedback grading={grading} /></Box>
        </Box>}
        {onReview && <ReviewPanel notes={ex.review_notes ?? []} verdict={ex.review_verdict} comment={ex.review_comment} cause={ex.review_cause} onChange={onReview} />}
        {admin && !!ex.review_history?.length && <Stack gap={6} mt="sm" pt="xs" style={{ borderTop: '1px solid var(--mantine-color-default-border)' }}>
          <Text size="xs" fw={650}>Historique de correction et de reprise</Text>
          {[...ex.review_history].reverse().map((entry, i) => <Box key={i}>
            <Group gap={6}>
              <Badge size="xs" color={entry.status === 'failed' ? 'red' : entry.status === 'ok' || entry.status === 'accepted' ? 'teal' : 'gray'}>
                {entry.status === 'ok' ? 'Repris · OK agent' : entry.status === 'failed' ? 'Échec de reprise' : entry.status === 'accepted' ? 'Accepté par vous' : entry.status === 'disliked' ? 'À reprendre' : 'Avis retiré'}
              </Badge>
              <Text size="xs" c="dimmed">{new Date(entry.at).toLocaleString('fr-FR')}</Text>
            </Group>
            <Text size="xs" mt={3}>{entry.summary}</Text>
            {entry.reason && <Text size="xs" c="red">{entry.reason}</Text>}
            {(entry.comment || entry.previous?.comment) && <Text size="xs">Votre demande : {entry.comment || entry.previous?.comment}</Text>}
            {entry.goldfish && <Text size="xs" c={entry.goldfish.flag ? 'red' : 'dimmed'}>
              Goldfish{entry.goldfish.reader ? ` (${entry.goldfish.reader})` : ''} : {entry.goldfish.flag ? (entry.goldfish.notes ?? []).join(' · ') || 'Réserves à vérifier' : 'Aucun problème signalé'}
            </Text>}
          </Box>)}
        </Stack>}
      </>} />
  </Paper>
}
