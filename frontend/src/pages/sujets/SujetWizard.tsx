// Assistant de création de sujets (docs/idees/forge-sujets-decisions.md, maquette
// docs/idees/assistant-sujets-maquette.html). Cinq étapes : classes et type, contenu,
// réglages, plan, aperçu. Un récapitulatif reste visible à droite des trois premières.
// La rédaction par l'IA tourne en tâche de fond : la fenêtre peut se fermer, le sujet
// se rouvre depuis la liste.
//
// Mise en page : chaque étape tient dans la fenêtre, sans faire défiler la page. Seules
// les listes longues par nature (compétences du niveau, cartes de l'aperçu) défilent
// dans leur propre cadre ; la barre des étapes et les boutons restent toujours visibles.
import {
  ActionIcon, Alert, Badge, Box, Button, Card, Group, Modal, Radio, ScrollArea, SegmentedControl,
  SimpleGrid, Stack, Switch, Table, Text, Textarea, ThemeIcon, Tooltip, UnstyledButton,
} from '@mantine/core'
import { notifications } from '@mantine/notifications'
import {
  ArrowDown, ArrowLeft, ArrowRight, ArrowUp, BookOpenCheck, Check, Info, MessageSquareText, Repeat,
  Sparkles, Trash2, Wand2,
} from 'lucide-react'
import { useEffect, useState, type CSSProperties, type ReactNode } from 'react'
import { api } from '../../api'
import CompetencyMatrixStep, { type Matrix } from '../subjects/CompetencyMatrixStep'
import GuidesBlock from './GuidesBlock'
import SujetPreview from './SujetPreview'
import {
  bands, fmtPoints, formatLabel, KIND_TEXT, MODE_INFO, MODES, shares, SOURCE_LABEL,
  type ClassInfo, type Kind, type PlanItem, type Sujet, type SujetSettings,
} from './types'

export type SujetClass = { id: string; name: string; grade_level: string; student_count?: number; program_id?: string | null }

const STEPS = ['Classes et type', 'Contenu', 'Réglages', 'Plan', 'Aperçu']
const KINDS: Kind[] = ['flash', 'varie', 'probleme', 'remediation', 'examen']
const KIND_LABEL: Record<Kind, string> = {
  flash: 'Flash', varie: 'Varié', probleme: 'Problème', remediation: 'Remédiation', examen: 'Examen',
}
const PROMPT_CHIPS = ['contexte local (agriculture, artisanat)', 'plus de calcul mental', 'insister sur la méthode', 'pas de QCM']
const FILL: CSSProperties = { flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column' }

// ------------------------------------------------------------------ petits éléments
function StepBar({ step, onPick }: { step: number; onPick: (i: number) => void }) {
  return (
    <Group gap={4} wrap="nowrap">
      {STEPS.map((label, i) => {
        const done = i < step
        const on = i === step
        const can = done && step < 4
        return (
          <Group key={label} gap={4} wrap="nowrap">
            {i > 0 && <Box w={14} h={2} style={{ borderRadius: 1, background: done || on ? 'var(--mantine-color-indigo-filled)' : 'var(--mantine-color-default-border)' }} />}
            <UnstyledButton onClick={() => can && onPick(i)} disabled={!can}
              style={{
                display: 'flex', alignItems: 'center', gap: 6, padding: '4px 10px 4px 4px', borderRadius: 999,
                background: on ? 'var(--mantine-color-indigo-light)' : undefined, cursor: can ? 'pointer' : 'default',
              }}>
              <ThemeIcon size={22} radius="xl" variant={done || on ? 'filled' : 'default'} color="indigo">
                {done ? <Check size={13} /> : <Text fz={11} fw={700}>{i + 1}</Text>}
              </ThemeIcon>
              <Text size="xs" fw={on ? 700 : 500} c={on ? undefined : 'dimmed'} style={{ whiteSpace: 'nowrap' }}>{label}</Text>
            </UnstyledButton>
          </Group>
        )
      })}
    </Group>
  )
}

// Petit schéma de la page de chaque type (décision 76).
function KindSketch({ kind, on }: { kind: Kind; on: boolean }) {
  const ink = on ? 'var(--mantine-color-indigo-filled)' : 'var(--mantine-color-gray-5)'
  const soft = on ? 'var(--mantine-color-indigo-2)' : 'var(--mantine-color-gray-3)'
  const accent = on ? 'var(--mantine-color-grape-5)' : 'var(--mantine-color-gray-4)'
  const b = (x: number, y: number, w: number, h: number, fill = soft) => <rect x={x} y={y} width={w} height={h} rx={1.2} fill={fill} />
  const page = (dx = 0, dy = 0, fill = 'var(--mantine-color-body)') => (
    <rect x={1 + dx} y={1 + dy} width={34} height={46} rx={2.5} fill={fill} stroke={ink} strokeWidth={1.2} />)
  const body: Record<Kind, ReactNode> = {
    flash: <>{page()}{[0, 1, 2].flatMap((r) => [b(5, 6 + r * 13, 12, 10), b(19, 6 + r * 13, 12, 10)])}</>,
    varie: <>{page()}{b(5, 5, 26, 5)}{b(5, 12, 26, 8)}{b(5, 22, 26, 8)}{b(5, 32, 26, 11, accent)}</>,
    probleme: <>{page()}{b(5, 5, 26, 38, soft)}{b(8, 31, 6, 9, accent)}{b(15, 24, 6, 16, accent)}{b(22, 16, 6, 24, accent)}</>,
    remediation: <>{page(4, -1, soft)}{page(2, 0, 'var(--mantine-color-body)')}{page(0, 1)}{b(5, 8, 26, 8)}{b(5, 19, 26, 8, accent)}{b(5, 30, 26, 8)}</>,
    examen: <>{page()}{b(5, 5, 26, 4, ink)}{b(5, 12, 26, 6)}{b(5, 20, 26, 6)}{b(5, 28, 26, 6)}{b(5, 36, 26, 7, accent)}</>,
  }
  return <svg width={50} height={64} viewBox="-1 -1 40 52" aria-hidden style={{ flexShrink: 0 }}>{body[kind]}</svg>
}

function Tile({ on, disabled, onClick, children, style }: {
  on: boolean; disabled?: boolean; onClick: () => void; children: ReactNode; style?: CSSProperties
}) {
  return (
    <UnstyledButton disabled={disabled} aria-pressed={on} onClick={onClick}
      style={{
        padding: '10px 12px', borderRadius: 'var(--mantine-radius-md)', transition: 'border-color 120ms, background 120ms',
        border: `1.5px solid ${on ? 'var(--mantine-color-indigo-filled)' : 'var(--mantine-color-default-border)'}`,
        background: on ? 'var(--mantine-color-indigo-light)' : 'var(--mantine-color-body)',
        opacity: disabled ? 0.45 : 1, cursor: disabled ? 'not-allowed' : 'pointer', ...style,
      }}>
      {children}
    </UnstyledButton>
  )
}

function Heading({ title, hint, right }: { title: string; hint?: ReactNode; right?: ReactNode }) {
  return (
    <Group justify="space-between" align="flex-end" wrap="nowrap" gap="md">
      <div style={{ minWidth: 0 }}>
        <Text fw={700} size="lg" lh={1.25}>{title}</Text>
        {hint && <Text size="xs" c="dimmed">{hint}</Text>}
      </div>
      {right}
    </Group>
  )
}

function Panel({ title, extra, children, style }: { title: string; extra?: ReactNode; children: ReactNode; style?: CSSProperties }) {
  return (
    <Card withBorder padding="sm" radius="md" style={style}>
      <Group justify="space-between" mb={8} wrap="nowrap"><Text size="sm" fw={650}>{title}</Text>{extra}</Group>
      {children}
    </Card>
  )
}

function LevelDots({ level }: { level: number }) {
  return (
    <Tooltip label={['', 'Facile', 'Moyen', 'Difficile'][level] ?? ''}>
      <Group gap={2} wrap="nowrap">
        {[1, 2, 3].map((i) => <Box key={i} w={6} h={6} style={{ borderRadius: 3, background: i <= level ? 'var(--mantine-color-indigo-filled)' : 'var(--mantine-color-default-border)' }} />)}
      </Group>
    </Tooltip>
  )
}

function Recap({ classes, info, kind, kindLabel, comps, s, minutes }: {
  classes: SujetClass[]; info: ClassInfo | null; kind: Kind | null; kindLabel: string
  comps: number; s: SujetSettings; minutes: number | null
}) {
  const sh = shares(s.modes, kind)
  const Row = ({ k, v }: { k: string; v: ReactNode }) => (
    <Group justify="space-between" wrap="nowrap" align="flex-start" py={6} gap="sm"
      style={{ borderBottom: '1px solid var(--mantine-color-default-border)' }}>
      <Text size="xs" c="dimmed" style={{ flexShrink: 0 }}>{k}</Text>
      <Text size="xs" fw={600} ta="right">{v}</Text>
    </Group>
  )
  const students = classes.reduce((n, c) => n + (c.student_count ?? 0), 0)
  return (
    <Card withBorder padding="sm" radius="md" bg="var(--mantine-color-default-hover)" h="100%">
      <Text fw={700} size="sm" mb={2}>Votre sujet</Text>
      <Row k="Classes" v={classes.length ? `${classes.map((c) => c.name).join(', ')} · ${students} él.` : '—'} />
      <Row k="Type" v={kindLabel || '—'} />
      <Row k="Compétences" v={comps || '—'} />
      <Row k="Copie" v={`${s.pages} page${s.pages > 1 ? 's' : ''} · ${s.note === 'control' ? `contrôle /${s.base}` : 'entraînement'}`} />
      <Row k="Durée" v={minutes ? `≈ ${minutes} min` : 'calculée au plan'} />
      <Box py={6} style={{ borderBottom: '1px solid var(--mantine-color-default-border)' }}>
        <Group justify="space-between" mb={4}><Text size="xs" c="dimmed">Réponses</Text>
          <Text size="xs" fw={600}>{sh.length ? `${sh.length} mode${sh.length > 1 ? 's' : ''}` : '—'}</Text></Group>
        <Group gap={0} h={6} style={{ borderRadius: 3, overflow: 'hidden', background: 'var(--mantine-color-default-border)' }}>
          {sh.map((x) => <Box key={x.mode} h="100%" style={{ width: `${x.pct}%`, background: `var(--mantine-color-${MODE_INFO[x.mode].color}-filled)` }} />)}
        </Group>
      </Box>
      <Row k="Niveaux" v={s.diff === 'commun' ? 'sujet commun' : s.diff === 'perso' ? 'personnalisé'
        : kind === 'probleme' ? '3 paliers' : `${s.n_levels} niveaux`} />
      <Row k="Guides" v={!s.guides ? 'non' : s.guides_all ? 'pour tous' : `selon le niveau · ${s.reach} %`} />
      <Row k="Anti-triche" v={s.anticheat ? 'jumelles entre voisins' : 'non'} />
      <Text size="xs" c="dimmed" mt="sm" lh={1.4}>
        {kind === 'remediation' ? 'Remédiation : chaque copie suit les besoins de l’élève.'
          : info && !info.classes.some((c) => c.corrected) ? 'Aucune copie corrigée : niveaux des élèves inconnus.'
          : 'Les sujets prêts qui correspondent sont proposés au plan, sans appel à l’IA.'}
      </Text>
    </Card>
  )
}

// ------------------------------------------------------------------ l'assistant
export default function SujetWizard({ opened, classes, resumeId, onClose, onCreated }: {
  opened: boolean; classes: SujetClass[]; resumeId?: string | null
  onClose: () => void; onCreated: () => void
}) {
  const [step, setStep] = useState(0)
  const [classIds, setClassIds] = useState<string[]>([])
  const [info, setInfo] = useState<ClassInfo | null>(null)
  const [kind, setKind] = useState<Kind | null>(null)
  const [comps, setComps] = useState<string[]>([])
  const [prompt, setPrompt] = useState('')
  const [s, setS] = useState<SujetSettings>({
    pages: 1, note: 'control', base: 20, modes: ['cv', 'ocr1', 'ocrn'], diff: 'commun', n_levels: 3,
    guides: true, guides_all: false, reach: 25, anticheat: true,
  })
  const [assignments, setAssignments] = useState<Record<string, string>>({})
  const [splitOpen, setSplitOpen] = useState(false)
  const [sujet, setSujet] = useState<Sujet | null>(null)
  const [busy, setBusy] = useState(false)
  const [replace, setReplace] = useState<{ version: number; n: number | null } | null>(null)
  const [tier, setTier] = useState(0)

  function reset() {
    setStep(0); setClassIds([]); setInfo(null); setKind(null); setComps([]); setPrompt('')
    setSujet(null); setAssignments({}); setTier(0)
  }
  function close() { reset(); onClose() }

  // reprise d'un sujet depuis la liste : au plan pour un brouillon, sinon à l'aperçu
  useEffect(() => {
    if (!opened || !resumeId) return
    api.get<Sujet>(`/api/sujets/${resumeId}`).then((x) => {
      setSujet(x); setKind(x.kind); setClassIds(x.class_ids); setComps(x.competency_ids)
      setS(x.settings); setPrompt(x.prompt || ''); setStep(x.status === 'draft' ? 3 : 4)
    }).catch((e) => notifications.show({ color: 'red', message: (e as Error).message }))
  }, [opened, resumeId])

  const selected = classes.filter((c) => classIds.includes(c.id))
  const grade = selected[0]?.grade_level
  useEffect(() => {
    if (!classIds.length) { setInfo(null); return }
    let active = true
    api.get<ClassInfo>(`/api/sujets/classes?class_ids=${classIds.join(',')}`)
      .then((x) => {
        if (!active) return
        setInfo(x)
        // un type absent pour ce niveau (Examen sans gabarit) ne reste pas choisi
        setKind((k) => (k && !x.kinds.some((y) => y.kind === k) ? null : k))
      })
      .catch((e) => notifications.show({ color: 'red', message: (e as Error).message }))
    return () => { active = false }
  }, [classIds.join(',')])

  const kindInfo = info?.kinds.find((k) => k.kind === kind)
  const kindLabel = kindInfo ? `${kindInfo.label}${kindInfo.exam ? ` · ${kindInfo.exam}` : ''}` : (kind ? KIND_LABEL[kind] : '')

  function chooseKind(k: Kind) {
    setKind(k)
    const d = info?.kinds.find((x) => x.kind === k)?.defaults
    if (d) setS({ ...d })
    setAssignments({})
  }

  // Remédiation et Examen : compétences déjà évaluées cochées d'avance (décisions 30, 31)
  function onMatrixLoaded(m: Matrix) {
    if ((kind === 'remediation' || kind === 'examen') && comps.length === 0) {
      const evaluated = m.domains.flatMap((d) => d.chapters.flatMap((ch) => ch.competencies))
        .filter((c) => Object.values(c.mastery_by_class).some((v) => v !== null && v !== undefined))
        .map((c) => c.id)
      if (evaluated.length) setComps(evaluated)
    }
  }

  const noHistory = (info?.classes ?? []).filter((c) => c.corrected === 0)
  const tierKeys = kind === 'probleme' ? ['p0', 'p1', 'p2'] : bands(s.n_levels).map((_, i) => `n${i + 1}`)
  const tierLabels = kind === 'probleme' ? ['Accompagné (1–4)', 'Guidé (5–7)', 'Autonome (8–10)']
    : bands(s.n_levels).map((b, i) => `Niveau ${i + 1} (${b[0]}–${b[1]})`)
  const needsSplit = s.diff === 'niveau' && noHistory.length > 0
    && noHistory.some((c) => c.students.some((st) => !assignments[st.id]))

  const blocker: string | null = (() => {
    if (step === 0) return !classIds.length ? 'Choisissez au moins une classe' : !kind ? 'Choisissez un type de sujet' : null
    if (step === 1) return comps.length ? null : 'Cochez au moins une compétence'
    if (step === 2) {
      if (!shares(s.modes, kind).length) return 'Cochez au moins un mode de réponse'
      if (needsSplit) return 'Répartissez les élèves sans historique'
    }
    if (step === 3 && sujet && !sujet.plan.some((v) => v.items.length)) return 'Le plan est vide'
    return null
  })()

  const body = () => ({
    class_ids: classIds, kind, competency_ids: comps, prompt,
    settings: { ...s, assignments }, subject_id: info?.subject_id,
  })

  async function toPlan() {
    setBusy(true)
    try {
      const x = sujet && sujet.status === 'draft'
        ? await api.put<Sujet>(`/api/sujets/${sujet.id}`, body())
        : await api.post<Sujet>('/api/sujets', body())
      setSujet(x); setTier(0); setStep(3)
    } catch (e) {
      notifications.show({ color: 'red', message: (e as Error).message })
    } finally { setBusy(false) }
  }

  async function next() {
    if (blocker) return
    if (step === 2) return toPlan()
    if (step === 3 && sujet) {
      setBusy(true)
      try {
        const x = await api.post<Sujet>(`/api/sujets/${sujet.id}/start`, { assignments })
        setSujet(x); setStep(4); onCreated()
      } catch (e) {
        notifications.show({ color: 'red', message: (e as Error).message })
      } finally { setBusy(false) }
      return
    }
    setStep(step + 1)
  }

  async function planEdit(payload: Record<string, unknown>) {
    if (!sujet) return
    try {
      setSujet({ ...(await api.patch<Sujet>(`/api/sujets/${sujet.id}/plan`, { version: tier, ...payload })), ready: sujet.ready })
    } catch (e) { notifications.show({ color: 'red', message: (e as Error).message }) }
  }
  async function amend() {
    if (!sujet) return
    setBusy(true)
    try {
      setSujet({ ...(await api.post<Sujet>(`/api/sujets/${sujet.id}/amend`, { prompt })), ready: sujet.ready })
      notifications.show({ color: 'blue', message: 'Plan revu d’après votre consigne' })
    } catch (e) { notifications.show({ color: 'red', message: (e as Error).message }) } finally { setBusy(false) }
  }
  async function useReady(id: string) {
    if (!sujet) return
    setBusy(true)
    try {
      setSujet(await api.post<Sujet>(`/api/sujets/${sujet.id}/use-ready/${id}`)); setStep(4); onCreated()
    } catch (e) { notifications.show({ color: 'red', message: (e as Error).message }) } finally { setBusy(false) }
  }

  // ------------------------------------------------------------------ 1. classes et type
  const stepStart = (
    <Stack gap="lg" style={FILL}>
      <Stack gap="xs">
        <Heading title="Pour quelles classes ?" hint="Plusieurs classes du même niveau : un seul sujet, une passation par classe." />
        <Box style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(180px, 1fr))', gap: 10 }}>
          {classes.map((c) => {
            const on = classIds.includes(c.id)
            const off = !on && !!grade && (c.grade_level !== grade || (selected[0]?.program_id ?? null) !== (c.program_id ?? null))
            const ci = info?.classes.find((x) => x.id === c.id)
            return (
              <Tile key={c.id} on={on} disabled={off}
                onClick={() => { setClassIds(on ? classIds.filter((x) => x !== c.id) : [...classIds, c.id]); setAssignments({}) }}>
                <Group justify="space-between" wrap="nowrap" gap="xs">
                  <Text fw={700}>{c.name}</Text>
                  {on ? <ThemeIcon size={18} radius="xl" color="indigo"><Check size={12} /></ThemeIcon>
                    : <Badge variant="light" size="xs" color="gray">{c.grade_level}</Badge>}
                </Group>
                <Text size="xs" c="dimmed" mt={2}>
                  {c.student_count ?? '…'} élèves
                  {off ? ' · autre niveau' : ci ? ` · ${ci.corrected ? `${ci.corrected} corrigé${ci.corrected > 1 ? 's' : ''}` : 'niveaux inconnus'}` : ''}
                </Text>
              </Tile>
            )
          })}
        </Box>
      </Stack>
      <Stack gap="xs">
        <Heading title="Quel sujet ?" hint="Le type préremplit les réglages. « Examen » n’apparaît que si un gabarit officiel existe pour ce niveau." />
        <SimpleGrid cols={{ base: 2, sm: 3, lg: 5 }} spacing={10}>
          {KINDS.map((k) => {
            const ki = info?.kinds.find((x) => x.kind === k)
            if (info && !ki) return null
            const on = kind === k
            return (
              <Tile key={k} on={on} disabled={!info} onClick={() => chooseKind(k)} style={{ padding: '14px 12px' }}>
                <Stack gap={8} align="center">
                  <KindSketch kind={k} on={on} />
                  <Stack gap={2} align="center">
                    <Text fw={700}>{KIND_LABEL[k]}</Text>
                    {ki?.exam && <Badge size="xs" variant="light" color="grape">{ki.exam}</Badge>}
                    <Text size="xs" c="dimmed" ta="center" lh={1.35}>{KIND_TEXT[k]}</Text>
                  </Stack>
                </Stack>
              </Tile>
            )
          })}
        </SimpleGrid>
        {!info && <Text size="xs" c="dimmed">Choisissez d’abord une classe.</Text>}
      </Stack>
    </Stack>
  )

  // ------------------------------------------------------------------ 2. contenu
  const stepContent = (
    <Stack gap="sm" style={FILL}>
      <Heading title="Sur quoi ?"
        hint={kind === 'remediation' ? 'Les compétences évaluées depuis la rentrée sont cochées : chaque élève reçoit d’abord ce qui lui manque.'
          : kind === 'examen' ? 'Les compétences déjà évaluées sont cochées : corrigez au besoin.'
          : 'Cochez les compétences du sujet. Une compétence sans carte en banque sera écrite par l’IA.'}
        right={<Group gap="xs" wrap="nowrap">
          <Badge size="lg" variant={comps.length ? 'filled' : 'light'}>{comps.length} cochée{comps.length > 1 ? 's' : ''}</Badge>
          <Button size="xs" variant="subtle" color="gray" disabled={!comps.length} onClick={() => setComps([])}>Tout décocher</Button>
        </Group>} />
      <Box style={FILL}>
        <CompetencyMatrixStep gradeLevel={grade} classId={classIds[0]} subjectId={info?.subject_id || 'math'}
          selected={comps} onChange={setComps} onMatrix={onMatrixLoaded} allowEmpty sansIndigo />
      </Box>
      <Card withBorder padding="xs" radius="md" style={{ flexShrink: 0 }}>
        <Group gap="sm" wrap="nowrap" align="flex-start">
          <ThemeIcon variant="light" size={28} radius="md" mt={2}><MessageSquareText size={15} /></ThemeIcon>
          <Stack gap={6} style={{ flex: 1, minWidth: 0 }}>
            <Group justify="space-between" wrap="nowrap">
              <Text size="sm" fw={650}>Votre demande <Text span size="xs" c="dimmed" fw={400}>· facultative · les réglages l’emportent · jamais publiée</Text></Text>
              <Text size="xs" c="dimmed">{prompt.length} / 1000</Text>
            </Group>
            <Textarea rows={2} maxLength={1000} value={prompt} size="sm"
              onChange={(e) => setPrompt(e.currentTarget.value)}
              placeholder="Ex. : insister sur l’angle arrondi au degré, situations tirées de l’agriculture." />
            <Group gap={6}>{PROMPT_CHIPS.map((c) => (
              <Button key={c} size="compact-xs" variant="default" radius="xl"
                onClick={() => setPrompt((p) => (p.trim() ? `${p.trim()}, ${c}` : c).slice(0, 1000))}>+ {c}</Button>
            ))}</Group>
          </Stack>
        </Group>
      </Card>
    </Stack>
  )

  // ------------------------------------------------------------------ 3. réglages
  const sh = shares(s.modes, kind)
  const notes: string[] = []
  if (kind === 'probleme' && !s.modes.includes('ocrn')) notes.push('Sans OCR multiligne, pas de palier autonome : les élèves les plus à l’aise auront le palier guidé.')
  if (kind === 'examen' && !s.modes.includes('ocrn')) notes.push('Sans OCR multiligne, seuls les tests objectifs et les exercices courts du gabarit sont gardés.')
  if (s.diff !== 'commun') notes.push('Les niveaux bas reçoivent plus de Computer Vision, parmi les modes cochés.')
  const stepSettings = (
    <Stack gap="sm" style={FILL}>
      <Heading title="Réglages" hint={`Préremplis par le type « ${kindLabel} ». Ils valent pour toutes les classes et toutes les copies.`} />
      <SimpleGrid cols={3} spacing="sm">
        <Panel title="La copie">
          <Stack gap={10}>
            <div>
              <Text size="xs" c="dimmed" mb={4}>Nombre de pages · la durée en découle</Text>
              <SegmentedControl fullWidth size="xs" value={String(s.pages)} onChange={(v) => setS({ ...s, pages: Number(v) })} data={['1', '2', '3', '4']} />
            </div>
            <div>
              <Text size="xs" c="dimmed" mb={4}>Note</Text>
              <SegmentedControl fullWidth size="xs" value={s.note} onChange={(v) => setS({ ...s, note: v as SujetSettings['note'] })}
                data={[{ value: 'control', label: 'Contrôle noté' }, { value: 'training', label: 'Entraînement' }]} />
              <Group gap={8} mt={6} wrap="nowrap" style={{ opacity: s.note === 'control' ? 1 : 0.45 }}>
                <Text size="xs" c="dimmed">Noté sur</Text>
                <SegmentedControl size="xs" style={{ flex: 1 }} value={String(s.base)} onChange={(v) => setS({ ...s, base: Number(v) })} disabled={s.note !== 'control'}
                  data={['5', '10', '20'].map((b) => ({ value: b, label: b }))} />
              </Group>
            </div>
            <Group justify="space-between" wrap="nowrap" align="flex-start" pt={4} style={{ borderTop: '1px solid var(--mantine-color-default-border)' }}>
              <div><Text size="sm" fw={600}>Anti-triche</Text>
                <Text size="xs" c="dimmed">Valeurs différentes entre voisins, propositions mélangées.</Text></div>
              <Switch mt={4} checked={s.anticheat} onChange={(e) => setS({ ...s, anticheat: e.currentTarget.checked })} aria-label="Anti-triche" />
            </Group>
          </Stack>
        </Panel>
        <Panel title="Réponses des élèves" extra={<Text size="xs" c="dimmed">plusieurs choix</Text>}>
          <Stack gap={6}>
            {MODES.map((m) => {
              const banned = kind === 'flash' && m === 'ocrn'
              const on = s.modes.includes(m) && !banned
              const color = MODE_INFO[m].color
              return (
                <UnstyledButton key={m} disabled={banned} aria-pressed={on}
                  onClick={() => setS({ ...s, modes: on ? s.modes.filter((x) => x !== m) : [...s.modes, m] })}
                  style={{ padding: '6px 8px', borderRadius: 8, opacity: banned ? 0.45 : 1,
                    border: `1px solid ${on ? `var(--mantine-color-${color}-filled)` : 'var(--mantine-color-default-border)'}`,
                    background: on ? `var(--mantine-color-${color}-light)` : undefined }}>
                  <Group gap={8} wrap="nowrap">
                    <ThemeIcon size={16} radius="sm" variant={on ? 'filled' : 'default'} color={color}>{on ? <Check size={11} /> : null}</ThemeIcon>
                    <div style={{ minWidth: 0 }}>
                      <Text size="sm" fw={600} lh={1.2}>{MODE_INFO[m].label}{banned && <Text span size="xs" c="orange" fw={400}> · pas en Flash</Text>}</Text>
                      <Text size="xs" c="dimmed" lh={1.3} lineClamp={2}>{MODE_INFO[m].desc}</Text>
                    </div>
                  </Group>
                </UnstyledButton>
              )
            })}
            <Group gap={0} h={8} mt={2} style={{ borderRadius: 4, overflow: 'hidden', background: 'var(--mantine-color-default-hover)' }}>
              {sh.map((x) => <Box key={x.mode} h="100%" style={{ width: `${x.pct}%`, background: `var(--mantine-color-${MODE_INFO[x.mode].color}-filled)` }} />)}
            </Group>
            <Text size="xs" c="dimmed" lh={1.3}>{sh.map((x) => `${MODE_INFO[x.mode].label} ${x.pct} %`).join(' · ') || 'Aucun mode coché'}</Text>
          </Stack>
        </Panel>
        <Panel title="Différenciation">
          <Radio.Group value={s.diff} onChange={(v) => setS({ ...s, diff: v as SujetSettings['diff'] })}>
            <Stack gap={8}>
              <Radio size="xs" value="commun" label="Sujet commun" description="mêmes exercices pour tous, avec des jumelles" />
              <Radio size="xs" value="niveau" label={kind === 'probleme' ? 'Trois paliers' : 'Par niveau'}
                description={kind === 'probleme' ? 'accompagné, guidé, autonome' : 'de 2 à 5 versions, selon chaque élève'} />
              <Radio size="xs" value="perso" label="Personnalisé" disabled={kind !== 'flash' && kind !== 'remediation'}
                description="une copie par élève · Flash et Remédiation" />
            </Stack>
          </Radio.Group>
          {s.diff === 'niveau' && kind !== 'probleme' && (
            <Group gap="xs" mt={10} wrap="nowrap"><Text size="xs">Niveaux</Text>
              <SegmentedControl size="xs" value={String(s.n_levels)} onChange={(v) => { setS({ ...s, n_levels: Number(v) }); setAssignments({}) }} data={['2', '3', '4', '5']} /></Group>
          )}
          {s.diff === 'niveau' && noHistory.length > 0 && (
            <Group mt={10} gap="xs" wrap="nowrap" justify="space-between" p={6}
              style={{ borderRadius: 6, background: `var(--mantine-color-${needsSplit ? 'orange' : 'green'}-light)` }}>
              <Text size="xs" lh={1.3}>{noHistory.map((c) => c.name).join(', ')} : niveaux inconnus.{needsSplit ? '' : ' Répartition faite.'}</Text>
              <Button size="compact-xs" variant="default" onClick={() => setSplitOpen(true)}>{needsSplit ? 'Répartir' : 'Revoir'}</Button>
            </Group>
          )}
        </Panel>
      </SimpleGrid>
      <GuidesBlock on={s.guides} all={s.guides_all} reach={s.reach} levels={info?.levels ?? []}
        onChange={(v) => setS({ ...s, ...v })} />
      {notes.length > 0 && (
        <Stack gap={2}>{notes.map((w) => (
          <Group key={w} gap={6} wrap="nowrap"><Info size={13} color="var(--mantine-color-blue-filled)" style={{ flexShrink: 0 }} /><Text size="xs" c="dimmed">{w}</Text></Group>
        ))}</Stack>
      )}
    </Stack>
  )

  // ------------------------------------------------------------------ 4. plan
  const plan = sujet?.plan ?? []
  const version = plan[Math.min(tier, Math.max(0, plan.length - 1))]
  const toWrite = sujet ? sujet.summary.new + sujet.summary.adapt : 0
  const Stat = ({ label, value, color }: { label: string; value: ReactNode; color?: string }) => (
    <Box p={8} style={{ borderRadius: 8, background: color ? `var(--mantine-color-${color}-light)` : 'var(--mantine-color-default-hover)' }}>
      <Text size="xs" c="dimmed">{label}</Text>
      <Text fw={700} size="lg" lh={1.2}>{value}</Text>
    </Box>
  )
  const stepPlan = !sujet ? null : (
    <Group align="stretch" wrap="nowrap" gap="md" style={{ flex: 1, minHeight: 0 }}>
      <Stack gap="sm" style={{ flex: 1, minWidth: 0, minHeight: 0 }}>
        <Heading title="Plan proposé" hint="Fait par le script à partir du gabarit et de la banque. Rien n’est encore écrit."
          right={plan.length > 1 ? (
            <SegmentedControl size="xs" value={String(tier)} onChange={(v) => setTier(Number(v))}
              data={plan.map((v, i) => ({ value: String(i), label: v.label }))} />) : undefined} />
        <Card withBorder padding={0} radius="md" style={{ flex: '0 1 auto', minHeight: 0, overflow: 'auto' }}>
          <Box>
            <Table verticalSpacing={7} horizontalSpacing="sm" fz="sm" highlightOnHover stickyHeader>
              <Table.Thead><Table.Tr>
                <Table.Th w={36}>n°</Table.Th><Table.Th>Rôle</Table.Th><Table.Th>Compétences</Table.Th><Table.Th>Format</Table.Th>
                <Table.Th>Niveau</Table.Th><Table.Th ta="right">Pts</Table.Th><Table.Th ta="right">Min</Table.Th>
                <Table.Th>Source</Table.Th><Table.Th w={150} />
              </Table.Tr></Table.Thead>
              <Table.Tbody>
                {(version?.items ?? []).map((it: PlanItem, i, all) => (
                  <Table.Tr key={it.n}>
                    <Table.Td fw={700}>{it.n}</Table.Td>
                    <Table.Td>
                      <Text size="sm" fw={500}>{it.role_label}</Text>
                      {it.ask && <Text size="xs" c="dimmed" lineClamp={1}>« {it.ask} »</Text>}
                    </Table.Td>
                    <Table.Td><Text size="xs">{it.codes.join(', ')}</Text></Table.Td>
                    <Table.Td><Text size="xs">{formatLabel(it.response_type)}</Text></Table.Td>
                    <Table.Td><LevelDots level={it.level} /></Table.Td>
                    <Table.Td ta="right">{fmtPoints(it.points)}</Table.Td>
                    <Table.Td ta="right">{Math.max(1, Math.round(it.seconds / 60))}</Table.Td>
                    <Table.Td>
                      <Group gap={4} wrap="nowrap">
                        <Badge size="sm" variant="light" color={SOURCE_LABEL[it.source].color}>
                          {it.source === 'bank' ? (it.relu ? 'Banque · relue' : 'Banque') : it.source === 'adapt' ? 'Adaptée' : 'À écrire'}</Badge>
                        {it.source !== 'bank' && it.fill && <Tooltip label="Écrite au second appel, d’après la place restante"><Badge size="sm" variant="outline" color="gray">comble</Badge></Tooltip>}
                      </Group>
                    </Table.Td>
                    <Table.Td>
                      <Group gap={0} wrap="nowrap" justify="flex-end">
                        <Tooltip label="Monter"><ActionIcon size="sm" variant="subtle" color="gray" disabled={i === 0} onClick={() => planEdit({ action: 'move', n: it.n, direction: -1 })}><ArrowUp size={14} /></ActionIcon></Tooltip>
                        <Tooltip label="Descendre"><ActionIcon size="sm" variant="subtle" color="gray" disabled={i === all.length - 1} onClick={() => planEdit({ action: 'move', n: it.n, direction: 1 })}><ArrowDown size={14} /></ActionIcon></Tooltip>
                        <Tooltip label="Remplacer par une carte de la banque"><ActionIcon size="sm" variant="subtle" onClick={() => setReplace({ version: tier, n: it.n })}><Repeat size={14} /></ActionIcon></Tooltip>
                        <Tooltip label="Faire écrire une nouvelle carte par l’IA"><ActionIcon size="sm" variant="subtle" color="teal" onClick={() => planEdit({ action: 'new', n: it.n })}><Wand2 size={14} /></ActionIcon></Tooltip>
                        <Tooltip label="Retirer"><ActionIcon size="sm" variant="subtle" color="red" onClick={() => planEdit({ action: 'remove', n: it.n })}><Trash2 size={14} /></ActionIcon></Tooltip>
                      </Group>
                    </Table.Td>
                  </Table.Tr>
                ))}
              </Table.Tbody>
            </Table>
            {!version?.items.length && <Text size="sm" c="dimmed" ta="center" py="xl">Plan vide : ajoutez une carte.</Text>}
          </Box>
        </Card>
        <Group gap="xs">
          <Button size="xs" variant="default" onClick={() => setReplace({ version: tier, n: null })}>+ Carte de la banque</Button>
          <Button size="xs" variant="default" onClick={() => planEdit({ action: 'new' })}>+ Carte à écrire</Button>
          <Tooltip label={prompt.trim() ? 'Un appel court à l’IA ajuste le plan à votre demande' : 'Écrivez d’abord une demande (étape Contenu)'}>
            <Button size="xs" variant="light" leftSection={<Sparkles size={14} />} disabled={!prompt.trim()} loading={busy} onClick={amend}>Revoir le plan avec l’IA</Button>
          </Tooltip>
        </Group>
      </Stack>
      <Stack gap="sm" w={290} style={{ flexShrink: 0, minHeight: 0 }}>
        {!!sujet.ready?.length && (
          <Card withBorder padding="sm" radius="md" style={{ borderColor: 'var(--mantine-color-indigo-filled)' }}>
            <Text fw={700} size="sm">{sujet.ready.length} sujet{sujet.ready.length > 1 ? 's' : ''} prêt{sujet.ready.length > 1 ? 's' : ''}</Text>
            <Text size="xs" c="dimmed" mb={6}>Aucun appel à l’IA · jamais passés par ces classes</Text>
            <Stack gap={6}>
              {sujet.ready.slice(0, 3).map((r) => (
                <Group key={r.id} justify="space-between" wrap="nowrap" gap="xs" p={6} style={{ borderRadius: 6, background: 'var(--mantine-color-default-hover)' }}>
                  <div style={{ minWidth: 0 }}>
                    <Text size="xs" fw={600} truncate>{r.title}</Text>
                    <Text size="xs" c="dimmed">{r.coverage} % · {r.items} ex. · {r.relu ? 'relu' : 'professeur'} · {r.uses}×</Text>
                  </div>
                  <Button size="compact-xs" variant="light" loading={busy} onClick={() => useReady(r.id)}>Utiliser</Button>
                </Group>
              ))}
            </Stack>
          </Card>
        )}
        <Card withBorder padding="sm" radius="md">
          <Text fw={700} size="sm" mb={8}>Ce que vous obtiendrez</Text>
          <SimpleGrid cols={2} spacing={6}>
            <Stat label="Durée" value={`≈ ${sujet.summary.minutes} min`} />
            <Stat label="Pages" value={s.pages} />
            <Stat label="De la banque" value={sujet.summary.bank} color="indigo" />
            <Stat label="À écrire" value={toWrite} color={toWrite ? 'teal' : undefined} />
          </SimpleGrid>
          <Text size="xs" c="dimmed" mt="sm" lh={1.4}>
            {toWrite > 0
              ? `≈ ${Math.round(sujet.summary.tokens_estimate / 1000)} k tokens · Opus, puis Sol, puis Argon. Les grandes cartes d’abord ; la place restante est comblée par la banque, puis par de petites cartes.`
              : 'Tout vient de la banque : aucun appel à l’IA, le sujet est prêt tout de suite.'}
          </Text>
        </Card>
        {!!sujet.progress.consigne_non_suivie?.length && (
          <Alert color="orange" p="xs" title="Demande non suivie">
            {sujet.progress.consigne_non_suivie.map((x) => <Text key={x} size="xs">{x}</Text>)}
          </Alert>
        )}
      </Stack>
    </Group>
  )

  const showRecap = step < 3
  const nextLabel = ['Continuer', 'Continuer', 'Voir le plan', toWrite === 0 ? 'Ouvrir l’aperçu' : 'Rédiger le sujet', ''][step]

  return (
    <Modal opened={opened} onClose={close} size="calc(100vw - 2rem)" centered padding="md"
      title={
        <Group justify="space-between" wrap="nowrap" gap="md">
          <Group gap="xs" wrap="nowrap" style={{ minWidth: 0 }}>
            <Text fw={750} size="lg" style={{ whiteSpace: 'nowrap' }}>Créer un sujet</Text>
            {selected.map((c) => <Badge key={c.id} variant="light">{c.name}</Badge>)}
            {kindLabel && <Badge variant="dot" color="grape">{kindLabel}</Badge>}
          </Group>
          <StepBar step={step} onPick={setStep} />
        </Group>
      }
      styles={{
        content: { height: 'calc(100dvh - 2rem)', maxHeight: 'calc(100dvh - 2rem)', display: 'flex', flexDirection: 'column', overflow: 'hidden' },
        header: { borderBottom: '1px solid var(--mantine-color-default-border)', paddingBlock: 10, minHeight: 0 },
        title: { flex: 1, minWidth: 0, marginRight: 'var(--mantine-spacing-md)' },
        body: { flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column', paddingTop: 'var(--mantine-spacing-sm)', paddingBottom: 0 },
      }}>
      <Box style={{ flex: 1, minHeight: 0, display: 'flex', gap: 'var(--mantine-spacing-md)' }}>
        {step === 4 && sujet ? (
          <SujetPreview sujetId={sujet.id} classes={classes} onDone={() => { onCreated(); close() }} />
        ) : (
          <>
            <Box style={{ ...FILL, minWidth: 0, overflow: 'auto' }}>
              {[stepStart, stepContent, stepSettings, stepPlan][step]}
            </Box>
            {showRecap && <Box w={250} style={{ flexShrink: 0 }} visibleFrom="md">
              <Recap classes={selected} info={info} kind={kind} kindLabel={kindLabel} comps={comps.length} s={s}
                minutes={sujet?.summary.minutes ?? null} />
            </Box>}
          </>
        )}
      </Box>
      {step < 4 && (
        <Group justify="space-between" py="sm" mt="sm" wrap="nowrap" style={{ borderTop: '1px solid var(--mantine-color-default-border)' }}>
          <Button variant="default" leftSection={<ArrowLeft size={16} />} onClick={() => (step === 0 ? close() : setStep(step - 1))}>
            {step === 0 ? 'Annuler' : 'Retour'}</Button>
          <Text size="xs" c={blocker ? 'orange.7' : 'dimmed'} ta="center">
            {blocker ?? `Étape ${step + 1} sur 5${step === 3 ? ' · vous pourrez fermer la fenêtre pendant la rédaction' : ''}`}
          </Text>
          <Button rightSection={<ArrowRight size={16} />} onClick={next} disabled={!!blocker} loading={busy}
            leftSection={step === 3 ? <BookOpenCheck size={16} /> : undefined}>{nextLabel}</Button>
        </Group>
      )}

      <Modal opened={splitOpen} onClose={() => setSplitOpen(false)} title="Répartir les élèves sans historique" size="xl">
        <Text size="sm" c="dimmed" mb="sm">Aucun sujet corrigé : choisissez le niveau de chaque élève. Par défaut, tout le monde est au niveau moyen.</Text>
        <Group mb="sm"><Button size="xs" variant="default" onClick={() => {
          const mid = tierKeys[Math.floor((tierKeys.length - 1) / 2)]
          const nextA = { ...assignments }
          noHistory.forEach((c) => c.students.forEach((st) => { nextA[st.id] = nextA[st.id] || mid }))
          setAssignments(nextA)
        }}>Tous au niveau moyen</Button></Group>
        <ScrollArea.Autosize mah="60vh">
          <Stack gap={4}>
            {noHistory.flatMap((c) => c.students.map((st) => (
              <Group key={st.id} justify="space-between" wrap="nowrap">
                <Text size="sm">{st.name} <Text span size="xs" c="dimmed">({c.name})</Text></Text>
                <SegmentedControl size="xs" value={assignments[st.id] || ''}
                  onChange={(v) => setAssignments({ ...assignments, [st.id]: v })}
                  data={tierKeys.map((k, i) => ({ value: k, label: tierLabels[i].split(' (')[0] }))} />
              </Group>
            )))}
          </Stack>
        </ScrollArea.Autosize>
        <Group justify="flex-end" mt="md"><Button onClick={() => setSplitOpen(false)}>Valider la répartition</Button></Group>
      </Modal>

      {replace && sujet && (
        <ReplaceModal sujetId={sujet.id} version={replace.version} n={replace.n} onClose={() => setReplace(null)}
          onPick={(id) => { planEdit({ action: replace.n == null ? 'add' : 'replace', n: replace.n, exercise_id: id }); setReplace(null) }} />
      )}
    </Modal>
  )
}

function ReplaceModal({ sujetId, version, n, onClose, onPick }: {
  sujetId: string; version: number; n: number | null; onClose: () => void; onPick: (id: string) => void
}) {
  const [rows, setRows] = useState<{ id: string; statement: string; response_type: string; difficulty: number; competency: string; relu: boolean; seconds: number }[] | null>(null)
  useEffect(() => {
    api.get<typeof rows>(`/api/sujets/${sujetId}/candidates?version=${version}${n != null ? `&n=${n}` : ''}`)
      .then(setRows).catch((e) => { notifications.show({ color: 'red', message: (e as Error).message }); setRows([]) })
  }, [sujetId, version, n])
  return (
    <Modal opened onClose={onClose} title={n == null ? 'Ajouter une carte de la banque' : `Remplacer la carte ${n}`} size="lg">
      <Text size="sm" c="dimmed" mb="sm">Mêmes compétences, format parmi les modes cochés, pas encore faites par ces classes.</Text>
      {rows === null ? <Text size="sm">Chargement…</Text> : rows.length === 0 ? <Alert color="orange">Aucune carte disponible dans la banque : faites-en écrire une par l’IA.</Alert> : (
        <Stack gap="xs">
          {rows.map((r) => (
            <Card key={r.id} withBorder padding="sm">
              <Group justify="space-between" wrap="nowrap" align="flex-start">
                <div style={{ minWidth: 0 }}>
                  <Text size="sm" lineClamp={3}>{r.statement}</Text>
                  <Group gap={4} mt={4}>
                    <Badge size="xs" variant="light" color={r.relu ? 'indigo' : 'gray'}>{r.relu ? 'relue par K&N' : 'publiée par un professeur'}</Badge>
                    <Badge size="xs" variant="light">{formatLabel(r.response_type)}</Badge>
                    <Badge size="xs" variant="light">{r.competency}</Badge>
                    <Badge size="xs" variant="light">{Math.max(1, Math.round(r.seconds / 60))} min</Badge>
                  </Group>
                </div>
                <Button size="xs" onClick={() => onPick(r.id)}>Choisir</Button>
              </Group>
            </Card>
          ))}
        </Stack>
      )}
    </Modal>
  )
}
