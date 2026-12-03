// Assistant de création de sujets (docs/idees/forge-sujets-decisions.md, maquette
// docs/idees/assistant-sujets-maquette.html). Cinq étapes : classes et type, contenu,
// réglages, plan, aperçu. Un récapitulatif reste visible à droite des quatre premières.
// La rédaction par l'IA tourne en tâche de fond : la fenêtre peut se fermer, le sujet
// se rouvre depuis la liste.
import {
  Alert, Badge, Box, Button, Card, Divider, Group, Modal, Radio, ScrollArea, SegmentedControl,
  SimpleGrid, Stack, Stepper, Switch, Table, Text, Textarea, ThemeIcon, Title, Tooltip, UnstyledButton,
} from '@mantine/core'
import { notifications } from '@mantine/notifications'
import {
  ArrowDown, ArrowLeft, ArrowRight, ArrowUp, BookOpenCheck, Check, GraduationCap, Layers, Puzzle,
  Repeat, Sparkles, Target, Trash2, Wand2, Zap,
} from 'lucide-react'
import { useEffect, useState, type ReactNode } from 'react'
import { api } from '../../api'
import CompetencyMatrixStep, { type Matrix } from '../subjects/CompetencyMatrixStep'
import GuidesBlock from './GuidesBlock'
import SujetPreview from './SujetPreview'
import {
  bands, KIND_TEXT, MODE_INFO, MODES, shares, SOURCE_LABEL,
  type ClassInfo, type Kind, type Mode, type PlanItem, type Sujet, type SujetSettings,
} from './types'

export type SujetClass = { id: string; name: string; grade_level: string; student_count?: number; program_id?: string | null }

const STEPS = [
  { label: 'Classes et type', desc: 'Pour qui, quoi' },
  { label: 'Contenu', desc: 'Compétences, consigne' },
  { label: 'Réglages', desc: 'Pages, réponses, guides' },
  { label: 'Plan', desc: 'Avant d’écrire' },
  { label: 'Aperçu', desc: 'Rédaction, retouches' },
]
const KIND_ICON: Record<Kind, typeof Zap> = {
  flash: Zap, varie: Layers, probleme: Puzzle, remediation: Target, examen: GraduationCap,
}
const PROMPT_CHIPS = ['contexte local (agriculture, artisanat)', 'plus de calcul mental', 'insister sur la méthode', 'pas de QCM']

function Recap({ classes, info, kind, kindLabel, comps, s, ready }: {
  classes: SujetClass[]; info: ClassInfo | null; kind: Kind | null; kindLabel: string
  comps: number; s: SujetSettings; ready: number | null
}) {
  const sh = shares(s.modes, kind)
  const Row = ({ k, v }: { k: string; v: ReactNode }) => (
    <Group justify="space-between" wrap="nowrap" align="flex-start" py={5}
      style={{ borderBottom: '1px solid var(--mantine-color-default-border)' }}>
      <Text size="xs" c="dimmed" style={{ flexShrink: 0 }}>{k}</Text>
      <Text size="xs" fw={550} ta="right">{v}</Text>
    </Group>
  )
  const students = classes.reduce((n, c) => n + (c.student_count ?? 0), 0)
  return (
    <Card withBorder padding="md" bg="var(--mantine-color-default-hover)" style={{ position: 'sticky', top: 0 }}>
      <Text fw={650} size="sm" mb={4}>Votre sujet</Text>
      <Row k="Classes" v={classes.length ? `${classes.map((c) => c.name).join(', ')} · ${students} élèves` : '—'} />
      <Row k="Type" v={kindLabel || '—'} />
      <Row k="Compétences" v={comps} />
      <Row k="Pages" v={`${s.pages} · ≈ ${s.pages * (kind === 'flash' ? 15 : 27)} min · ${s.note === 'control' ? `Contrôle /${s.base}` : 'Entraînement'}`} />
      <Row k="Réponses" v={sh.map((x) => `${MODE_INFO[x.mode].label} ${x.pct} %`).join(' · ') || '—'} />
      <Row k="Niveaux" v={s.diff === 'commun' ? 'Sujet commun' : s.diff === 'perso' ? 'Personnalisé'
        : kind === 'probleme' ? '3 paliers' : `${s.n_levels} niveaux`} />
      <Row k="Guides" v={!s.guides ? 'Non' : s.guides_all ? 'Pour tous' : `Selon le niveau · ${s.reach} %`} />
      <Row k="Anti-triche" v={s.anticheat ? 'Oui · jumelles entre voisins' : 'Non'} />
      {ready != null && ready > 0 ? (
        <Alert mt="sm" color="indigo" p="xs" title={`${ready} sujet${ready > 1 ? 's' : ''} prêt${ready > 1 ? 's' : ''}`}>
          <Text size="xs">Aucun appel à l'IA : ils sont proposés en tête du plan.</Text>
        </Alert>
      ) : (
        <Text size="xs" c="dimmed" mt="sm">
          {kind === 'remediation' ? 'Remédiation : copies regroupées par besoins.'
            : info && !info.classes.some((c) => c.corrected) ? 'Classes sans copie corrigée : niveaux inconnus.'
            : 'Les sujets prêts qui correspondent apparaîtront au plan.'}
        </Text>
      )}
    </Card>
  )
}

export default function SujetWizard({ opened, classes, resumeId, onClose, onCreated }: {
  opened: boolean; classes: SujetClass[]; resumeId?: string | null
  onClose: () => void; onCreated: () => void
}) {
  const [step, setStep] = useState(0)
  const [classIds, setClassIds] = useState<string[]>([])
  const [info, setInfo] = useState<ClassInfo | null>(null)
  const [kind, setKind] = useState<Kind | null>(null)
  const [comps, setComps] = useState<string[]>([])
  const [, setMatrix] = useState<Matrix | null>(null)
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

  // reprise d'un sujet depuis la liste : directement à l'aperçu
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
      .then((x) => { if (active) setInfo(x) })
      .catch((e) => notifications.show({ color: 'red', message: (e as Error).message }))
    return () => { active = false }
  }, [classIds.join(',')])

  const kindInfo = info?.kinds.find((k) => k.kind === kind)
  const kindLabel = kindInfo ? `${kindInfo.label}${kindInfo.exam ? ` · ${kindInfo.exam}` : ''}` : ''

  function chooseKind(k: Kind) {
    setKind(k)
    const d = info?.kinds.find((x) => x.kind === k)?.defaults
    if (d) setS({ ...d })
    setAssignments({})
  }

  // Remédiation et Examen : compétences déjà évaluées cochées d'avance (décisions 30, 31)
  function onMatrixLoaded(m: Matrix) {
    setMatrix(m)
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

  // ------------------------------------------------------------------ écrans
  const stepStart = (
    <Stack gap="lg">
      <div>
        <Title order={3}>Pour quelles classes ?</Title>
        <Text size="sm" c="dimmed">Plusieurs classes du même niveau : un seul sujet, une passation par classe.</Text>
      </div>
      <SimpleGrid cols={{ base: 1, xs: 2, md: 4 }} spacing="sm">
        {classes.map((c) => {
          const on = classIds.includes(c.id)
          const off = !on && !!grade && (c.grade_level !== grade || (selected[0]?.program_id ?? null) !== (c.program_id ?? null))
          const ci = info?.classes.find((x) => x.id === c.id)
          return (
            <UnstyledButton key={c.id} disabled={off} aria-pressed={on}
              onClick={() => { setClassIds(on ? classIds.filter((x) => x !== c.id) : [...classIds, c.id]); setAssignments({}) }}
              style={{
                padding: 'var(--mantine-spacing-sm) var(--mantine-spacing-md)', borderRadius: 'var(--mantine-radius-md)',
                border: `${on ? 2 : 1}px solid ${on ? 'var(--mantine-color-indigo-filled)' : 'var(--mantine-color-default-border)'}`,
                background: on ? 'var(--mantine-color-indigo-light)' : 'var(--mantine-color-body)', opacity: off ? 0.45 : 1,
                cursor: off ? 'not-allowed' : 'pointer',
              }}>
              <Group justify="space-between" wrap="nowrap">
                <Text fw={700}>{c.name}</Text><Badge variant="light" size="sm">{c.grade_level}</Badge>
              </Group>
              <Text size="xs" c="dimmed" mt={4}>{c.student_count ?? '…'} élèves{ci ? ` · ${ci.corrected} corrigé${ci.corrected > 1 ? 's' : ''}` : ''}</Text>
              {off ? <Text size="xs" c="dimmed">Autre niveau : parcours séparé</Text>
                : ci && (ci.corrected ? <Badge size="xs" color="green" variant="light" mt={4}>niveaux connus</Badge>
                  : <Badge size="xs" color="orange" variant="light" mt={4}>niveaux inconnus</Badge>)}
            </UnstyledButton>
          )
        })}
      </SimpleGrid>
      <div>
        <Title order={3}>Quel sujet ?</Title>
        <Text size="sm" c="dimmed">Le type préremplit les réglages. Examen n'apparaît que si un gabarit officiel existe pour ce niveau.</Text>
      </div>
      {!info ? <Text size="sm" c="dimmed">Choisissez d'abord une classe.</Text> : (
        <SimpleGrid cols={{ base: 1, xs: 2, md: 5 }} spacing="sm">
          {info.kinds.map((k) => {
            const Icon = KIND_ICON[k.kind]
            const on = kind === k.kind
            return (
              <UnstyledButton key={k.kind} onClick={() => chooseKind(k.kind)} aria-pressed={on}
                style={{
                  padding: 'var(--mantine-spacing-md)', borderRadius: 'var(--mantine-radius-md)',
                  border: `${on ? 2 : 1}px solid ${on ? 'var(--mantine-color-indigo-filled)' : 'var(--mantine-color-default-border)'}`,
                  background: on ? 'var(--mantine-color-indigo-light)' : 'var(--mantine-color-body)',
                }}>
                <Group gap="sm" wrap="nowrap">
                  <ThemeIcon size={34} variant={on ? 'filled' : 'light'}><Icon size={18} /></ThemeIcon>
                  <Text fw={650}>{k.label}{k.exam ? ` · ${k.exam}` : ''}</Text>
                </Group>
                <Text size="xs" c="dimmed" mt={6}>{KIND_TEXT[k.kind]}</Text>
              </UnstyledButton>
            )
          })}
        </SimpleGrid>
      )}
    </Stack>
  )

  const stepContent = (
    <Stack gap="md" style={{ minHeight: 0 }}>
      <Group justify="space-between" align="flex-end">
        <div>
          <Title order={3}>Sur quoi ?</Title>
          <Text size="sm" c="dimmed">
            {kind === 'remediation' ? 'Les compétences évaluées depuis la rentrée sont cochées : chaque élève recevra d’abord ce qui lui manque.'
              : kind === 'examen' ? 'Les compétences déjà évaluées sont cochées : corrigez au besoin.'
              : 'Le périmètre du sujet.'}
          </Text>
        </div>
        <Group gap="xs">
          <Badge size="lg" variant={comps.length ? 'filled' : 'light'}>{comps.length} cochée{comps.length > 1 ? 's' : ''}</Badge>
          <Button size="xs" variant="subtle" color="gray" disabled={!comps.length} onClick={() => setComps([])}>Tout décocher</Button>
        </Group>
      </Group>
      <Box style={{ height: 420, display: 'flex', flexDirection: 'column' }}>
        <CompetencyMatrixStep gradeLevel={grade} classId={classIds[0]} subjectId={info?.subject_id || 'math'}
          selected={comps} onChange={setComps} onMatrix={onMatrixLoaded} allowEmpty />
      </Box>
      <Card withBorder padding="md">
        <Group justify="space-between"><Text fw={600} size="sm">Précisez votre demande</Text>
          <Text size="xs" c="dimmed">facultatif · les réglages l'emportent · jamais publiée</Text></Group>
        <Textarea mt="xs" autosize minRows={2} maxLength={1000} value={prompt}
          onChange={(e) => setPrompt(e.currentTarget.value)}
          placeholder="Ex. : insister sur l'angle arrondi au degré, situations tirées de l'agriculture." />
        <Group justify="space-between" mt={6}>
          <Group gap={6}>{PROMPT_CHIPS.map((c) => (
            <Button key={c} size="compact-xs" variant="default" radius="xl"
              onClick={() => setPrompt((p) => (p.trim() ? `${p.trim()}, ${c}` : c).slice(0, 1000))}>+ {c}</Button>
          ))}</Group>
          <Text size="xs" c="dimmed">{prompt.length} / 1000</Text>
        </Group>
      </Card>
    </Stack>
  )

  const sh = shares(s.modes, kind)
  const warnings: string[] = []
  if (kind === 'probleme' && !s.modes.includes('ocrn')) warnings.push('Problème sans OCR multiligne : aucun palier autonome, les élèves forts auront le palier guidé.')
  if (kind === 'examen' && !s.modes.includes('ocrn')) warnings.push('Examen sans OCR multiligne : seuls les tests objectifs et les exercices courts du gabarit seront gardés.')
  if (s.diff !== 'commun') warnings.push('Les niveaux bas reçoivent plus de Computer Vision, parmi les modes cochés.')
  const stepSettings = (
    <Stack gap="md">
      <div><Title order={3}>Réglages</Title>
        <Text size="sm" c="dimmed">Préremplis par le type « {kindLabel} ». Ils valent pour toutes les classes et toutes les copies.</Text></div>
      <SimpleGrid cols={{ base: 1, md: 3 }} spacing="md">
        <Card withBorder padding="md"><Stack gap="sm">
          <div><Text size="sm" fw={600} mb={4}>Nombre de pages</Text>
            <SegmentedControl value={String(s.pages)} onChange={(v) => setS({ ...s, pages: Number(v) })} data={['1', '2', '3', '4']} />
            <Text size="xs" c="dimmed" mt={4}>Les pages fixent le plan, la durée en découle : ≈ {s.pages * (kind === 'flash' ? 15 : 27)} min.</Text></div>
          <div><Text size="sm" fw={600} mb={4}>Note</Text>
            <Group gap="xs">
              <SegmentedControl value={s.note} onChange={(v) => setS({ ...s, note: v as SujetSettings['note'] })}
                data={[{ value: 'control', label: 'Contrôle noté' }, { value: 'training', label: 'Entraînement' }]} />
              <SegmentedControl value={String(s.base)} onChange={(v) => setS({ ...s, base: Number(v) })}
                data={['5', '10', '20'].map((b) => ({ value: b, label: `/${b}` }))} />
            </Group></div>
          <Group justify="space-between" wrap="nowrap" align="flex-start">
            <div><Text size="sm" fw={600}>Anti-triche</Text>
              <Text size="xs" c="dimmed">Valeurs différentes entre voisins (jumelles), propositions mélangées.</Text></div>
            <Switch checked={s.anticheat} onChange={(e) => setS({ ...s, anticheat: e.currentTarget.checked })} aria-label="Anti-triche" />
          </Group>
        </Stack></Card>
        <Card withBorder padding="md"><Stack gap="xs">
          <Text size="sm" fw={600}>Réponses des élèves <Text span size="xs" c="dimmed" fw={400}>· plusieurs choix possibles</Text></Text>
          {MODES.map((m) => {
            const banned = kind === 'flash' && m === 'ocrn'
            const on = s.modes.includes(m) && !banned
            return (
              <UnstyledButton key={m} disabled={banned} aria-pressed={on}
                onClick={() => setS({ ...s, modes: on ? s.modes.filter((x) => x !== m) : [...s.modes, m] })}
                style={{ padding: 10, borderRadius: 8, opacity: banned ? 0.5 : 1,
                  border: `1px solid ${on ? `var(--mantine-color-${MODE_INFO[m].color}-filled)` : 'var(--mantine-color-default-border)'}`,
                  background: on ? `var(--mantine-color-${MODE_INFO[m].color}-light)` : undefined }}>
                <Group gap="xs" wrap="nowrap" align="flex-start">
                  <ThemeIcon size={18} radius="sm" variant={on ? 'filled' : 'default'} color={MODE_INFO[m].color}>{on ? <Check size={12} /> : null}</ThemeIcon>
                  <div><Text size="sm" fw={600}>{MODE_INFO[m].label}</Text>
                    <Text size="xs" c="dimmed">{MODE_INFO[m].desc}</Text>
                    {banned && <Text size="xs" c="orange">grisé pour Flash</Text>}</div>
                </Group>
              </UnstyledButton>
            )
          })}
          <Group gap={0} style={{ height: 12, borderRadius: 6, overflow: 'hidden', background: 'var(--mantine-color-default-hover)' }}>
            {sh.map((x) => <Box key={x.mode} style={{ width: `${x.pct}%`, height: '100%', background: `var(--mantine-color-${MODE_INFO[x.mode].color}-filled)` }} />)}
          </Group>
          <Text size="xs" c="dimmed">{sh.map((x) => `${MODE_INFO[x.mode].label} ${x.pct} %`).join(' · ')} — répartition de la banque, ramenée aux modes cochés.</Text>
        </Stack></Card>
        <Card withBorder padding="md"><Stack gap="xs">
          <Text size="sm" fw={600}>Différenciation</Text>
          <Radio.Group value={s.diff} onChange={(v) => setS({ ...s, diff: v as SujetSettings['diff'] })}>
            <Stack gap={8}>
              <Radio value="commun" label="Sujet commun" description="les mêmes exercices pour tous, avec des jumelles" />
              <Radio value="niveau" label={kind === 'probleme' ? 'Trois paliers' : 'Par niveau'}
                description={kind === 'probleme' ? 'accompagné (1 à 4), guidé (5 à 7), autonome (8 à 10)' : 'de 2 à 5 sujets, selon le niveau de chaque élève'} />
              <Radio value="perso" label="Personnalisé" disabled={kind !== 'flash' && kind !== 'remediation'}
                description="une copie par élève · Flash et Remédiation" />
            </Stack>
          </Radio.Group>
          {s.diff === 'niveau' && kind !== 'probleme' && (
            <Group gap="xs"><Text size="sm">Nombre de niveaux</Text>
              <SegmentedControl size="xs" value={String(s.n_levels)} onChange={(v) => { setS({ ...s, n_levels: Number(v) }); setAssignments({}) }} data={['2', '3', '4', '5']} /></Group>
          )}
          {s.diff === 'niveau' && noHistory.length > 0 && (
            <Alert color={needsSplit ? 'orange' : 'green'} p="xs">
              <Text size="xs">{noHistory.map((c) => c.name).join(', ')} : niveaux inconnus. {needsSplit ? '' : 'Répartition faite.'}</Text>
              <Button size="compact-xs" mt={6} variant="default" onClick={() => setSplitOpen(true)}>
                {needsSplit ? 'Répartir les élèves' : 'Revoir la répartition'}</Button>
            </Alert>
          )}
        </Stack></Card>
      </SimpleGrid>
      <GuidesBlock on={s.guides} all={s.guides_all} reach={s.reach} levels={info?.levels ?? []}
        onChange={(v) => setS({ ...s, ...v })} />
      {warnings.map((w) => <Alert key={w} color="blue" p="xs">{w}</Alert>)}
    </Stack>
  )

  const plan = sujet?.plan ?? []
  const version = plan[Math.min(tier, Math.max(0, plan.length - 1))]
  const stepPlan = !sujet ? null : (
    <Stack gap="md">
      {!!sujet.ready?.length && (
        <Stack gap="xs">
          <Group justify="space-between"><Title order={4}>Des sujets prêts correspondent</Title>
            <Text size="xs" c="dimmed">aucun appel à l'IA · jamais passés par ces classes</Text></Group>
          <SimpleGrid cols={{ base: 1, md: 3 }} spacing="sm">
            {sujet.ready.map((r) => (
              <Card key={r.id} withBorder padding="sm">
                <Text fw={600} size="sm">{r.title}</Text>
                <Group gap={4} mt={4}>
                  <Badge size="xs" variant="light" color={r.relu ? 'indigo' : 'gray'}>{r.relu ? 'relu par K&N' : 'publié par un professeur'}</Badge>
                  <Badge size="xs" variant="light">{r.coverage} % des compétences</Badge>
                  <Badge size="xs" variant="light">{r.items} exercices</Badge>
                </Group>
                <Text size="xs" c="dimmed" mt={4}>Utilisé {r.uses} fois</Text>
                <Button size="xs" mt="xs" variant="light" loading={busy} onClick={() => useReady(r.id)}>Utiliser ce sujet</Button>
              </Card>
            ))}
          </SimpleGrid>
          <Divider label="ou un nouveau sujet" labelPosition="center" />
        </Stack>
      )}
      <Group justify="space-between" align="flex-end">
        <div><Title order={4}>Plan proposé</Title>
          <Text size="sm" c="dimmed">Fait par le script à partir du gabarit et de la banque. Rien n'est encore écrit.</Text></div>
        {plan.length > 1 && (
          <SegmentedControl value={String(tier)} onChange={(v) => setTier(Number(v))}
            data={plan.map((v, i) => ({ value: String(i), label: v.label }))} />
        )}
      </Group>
      <ScrollArea type="auto">
        <Table striped verticalSpacing={6} fz="sm">
          <Table.Thead><Table.Tr>
            <Table.Th>n°</Table.Th><Table.Th>Rôle</Table.Th><Table.Th>Compétences</Table.Th><Table.Th>Format</Table.Th>
            <Table.Th>Pts</Table.Th><Table.Th>Min</Table.Th><Table.Th>Source</Table.Th><Table.Th>Écrit</Table.Th><Table.Th />
          </Table.Tr></Table.Thead>
          <Table.Tbody>
            {(version?.items ?? []).map((it: PlanItem) => (
              <Table.Tr key={it.n}>
                <Table.Td fw={650}>{it.n}</Table.Td>
                <Table.Td>{it.role_label}{it.ask && <Text size="xs" c="dimmed">« {it.ask} »</Text>}</Table.Td>
                <Table.Td><Text size="xs">{it.codes.join(', ')}</Text></Table.Td>
                <Table.Td><Text size="xs">{it.response_type}</Text></Table.Td>
                <Table.Td>{it.points ?? '—'}</Table.Td>
                <Table.Td>{Math.max(1, Math.round(it.seconds / 60))}</Table.Td>
                <Table.Td><Badge size="sm" variant="light" color={SOURCE_LABEL[it.source].color}>
                  {it.source === 'bank' ? (it.relu ? 'Banque · relu' : 'Banque') : SOURCE_LABEL[it.source].label}</Badge></Table.Td>
                <Table.Td><Text size="xs" c="dimmed">{it.source === 'bank' ? '—' : it.write === 'small' ? '2e appel (comble)' : '1er appel'}</Text></Table.Td>
                <Table.Td style={{ whiteSpace: 'nowrap' }}>
                  <Tooltip label="Monter"><Button size="compact-xs" variant="subtle" onClick={() => planEdit({ action: 'move', n: it.n, direction: -1 })}><ArrowUp size={13} /></Button></Tooltip>
                  <Tooltip label="Descendre"><Button size="compact-xs" variant="subtle" onClick={() => planEdit({ action: 'move', n: it.n, direction: 1 })}><ArrowDown size={13} /></Button></Tooltip>
                  <Tooltip label="Remplacer par une carte de la banque"><Button size="compact-xs" variant="subtle" onClick={() => setReplace({ version: tier, n: it.n })}><Repeat size={13} /></Button></Tooltip>
                  <Tooltip label="Faire écrire une nouvelle carte par l'IA"><Button size="compact-xs" variant="subtle" onClick={() => planEdit({ action: 'new', n: it.n })}><Wand2 size={13} /></Button></Tooltip>
                  <Tooltip label="Retirer"><Button size="compact-xs" variant="subtle" color="red" onClick={() => planEdit({ action: 'remove', n: it.n })}><Trash2 size={13} /></Button></Tooltip>
                </Table.Td>
              </Table.Tr>
            ))}
          </Table.Tbody>
        </Table>
      </ScrollArea>
      <Group>
        <Button size="xs" variant="default" onClick={() => setReplace({ version: tier, n: null })}>+ Ajouter une carte de la banque</Button>
        <Button size="xs" variant="default" onClick={() => planEdit({ action: 'new' })}>+ Ajouter une carte à écrire</Button>
        <Tooltip label={prompt.trim() ? 'Un appel court à l’IA ajuste le plan à votre consigne' : 'Écrivez d’abord une consigne (étape Contenu)'}>
          <Button size="xs" variant="light" leftSection={<Sparkles size={14} />} disabled={!prompt.trim()} loading={busy} onClick={amend}>Revoir le plan avec l'IA</Button>
        </Tooltip>
      </Group>
      <Group gap="lg" p="sm" style={{ background: 'var(--mantine-color-default-hover)', borderRadius: 8 }}>
        <Text size="sm">Durée <b>≈ {sujet.summary.minutes} min</b></Text>
        <Text size="sm">Pages <b>{s.pages}</b></Text>
        <Text size="sm">Banque <b>{sujet.summary.bank}</b></Text>
        <Text size="sm">À écrire <b>{sujet.summary.new} nouvelle{sujet.summary.new > 1 ? 's' : ''}, {sujet.summary.adapt} adaptée{sujet.summary.adapt > 1 ? 's' : ''}</b></Text>
      </Group>
      {!!sujet.progress.consigne_non_suivie?.length && (
        <Alert color="orange" title="Consigne non suivie">{sujet.progress.consigne_non_suivie.map((x) => <Text key={x} size="sm">{x}</Text>)}</Alert>
      )}
      {sujet.summary.new + sujet.summary.adapt > 0 ? (
        <Alert color="blue" p="xs">
          ≈ {Math.round(sujet.summary.tokens_estimate / 1000)} k tokens · moteurs : Opus, puis Sol, puis Argon. Les grandes cartes
          sont écrites d'abord ; la place restante est comblée par la banque, puis par de petites cartes.
        </Alert>
      ) : <Alert color="green" p="xs">Tout vient de la banque : aucun appel à l'IA, le sujet est prêt tout de suite.</Alert>}
    </Stack>
  )

  const showRecap = step < 3
  const nextLabel = ['Continuer', 'Continuer', 'Voir le plan', sujet && sujet.summary.new + sujet.summary.adapt === 0 ? 'Ouvrir l’aperçu' : 'Rédiger le sujet', ''][step]

  return (
    <Modal opened={opened} onClose={close} size="calc(100vw - 3rem)" centered
      title={<Group gap="xs"><Text fw={700}>Créer un sujet</Text>
        {selected.map((c) => <Badge key={c.id} variant="light">{c.name}</Badge>)}
        {kindLabel && <Badge variant="dot" color="grape">{kindLabel}</Badge>}</Group>}
      styles={{
        content: { height: 'calc(100vh - 3rem)', display: 'flex', flexDirection: 'column' },
        body: { flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column', paddingBottom: 0 },
      }}>
      <Stepper active={step} onStepClick={(i) => i < step && step < 4 && setStep(i)} allowNextStepsSelect={false} size="sm">
        {STEPS.map((x) => <Stepper.Step key={x.label} label={x.label} description={x.desc} />)}
      </Stepper>
      <Box style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column' }} mt="sm">
        {step === 4 && sujet ? (
          <SujetPreview sujetId={sujet.id} onDone={() => { onCreated(); close() }} />
        ) : (
          <ScrollArea style={{ flex: 1 }} type="auto">
            <Group align="flex-start" wrap="nowrap" gap="lg" py="xs">
              <Box style={{ flex: 1, minWidth: 0 }}>
                {[stepStart, stepContent, stepSettings, stepPlan][step]}
              </Box>
              {showRecap && <Box w={290} style={{ flexShrink: 0 }} visibleFrom="md">
                <Recap classes={selected} info={info} kind={kind} kindLabel={kindLabel} comps={comps.length} s={s} ready={sujet?.ready?.length ?? null} />
              </Box>}
            </Group>
          </ScrollArea>
        )}
      </Box>
      {step < 4 && (
        <Group justify="space-between" py="sm" mt="xs" style={{ borderTop: '1px solid var(--mantine-color-default-border)' }}>
          <Button variant="default" leftSection={<ArrowLeft size={16} />} onClick={() => (step === 0 ? close() : setStep(step - 1))}>
            {step === 0 ? 'Annuler' : 'Retour'}</Button>
          <Text size="xs" c="dimmed">Étape {step + 1} sur 5</Text>
          <Tooltip label={blocker} disabled={!blocker}>
            <Button rightSection={<ArrowRight size={16} />} onClick={next} disabled={!!blocker} loading={busy}
              leftSection={step === 3 ? <BookOpenCheck size={16} /> : undefined}>{nextLabel}</Button>
          </Tooltip>
        </Group>
      )}

      <Modal opened={splitOpen} onClose={() => setSplitOpen(false)} title="Répartir les élèves sans historique" size="xl">
        <Text size="sm" c="dimmed" mb="sm">Aucun sujet corrigé : choisissez le niveau de chaque élève. Par défaut, tout le monde est au niveau moyen.</Text>
        <Group mb="sm"><Button size="xs" variant="default" onClick={() => {
          const mid = tierKeys[Math.floor((tierKeys.length - 1) / 2)]
          const next = { ...assignments }
          noHistory.forEach((c) => c.students.forEach((st) => { next[st.id] = next[st.id] || mid }))
          setAssignments(next)
        }}>Tous au niveau moyen</Button></Group>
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
      <Text size="sm" c="dimmed" mb="sm">Mêmes compétences, format parmi les modes cochés, pas encore faites par ces classes. Indigo exclu.</Text>
      {rows === null ? <Text size="sm">Chargement…</Text> : rows.length === 0 ? <Alert color="orange">Aucune carte disponible dans la banque.</Alert> : (
        <Stack gap="xs">
          {rows.map((r) => (
            <Card key={r.id} withBorder padding="sm">
              <Group justify="space-between" wrap="nowrap" align="flex-start">
                <div style={{ minWidth: 0 }}>
                  <Text size="sm" lineClamp={3}>{r.statement}</Text>
                  <Group gap={4} mt={4}>
                    <Badge size="xs" variant="light" color={r.relu ? 'indigo' : 'gray'}>{r.relu ? 'relu par K&N' : 'publié par un professeur'}</Badge>
                    <Badge size="xs" variant="light">{r.response_type}</Badge>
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
