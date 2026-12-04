// Étape 5 de l'assistant : la rédaction en tâche de fond, puis l'aperçu et les retouches
// (décisions 7, 14, 19, 48, 63, 78). Quatre vues : imprimé, réponses attendues,
// micro-corrections, erreurs reconnues. Un clic sur une carte ouvre la barre latérale :
// « Essayer comme un élève », énoncé et jeux de valeurs, messages, guides, demande à l'IA.
// Chaque retouche est revérifiée par la forge ; une retouche fausse est refusée.
//
// Mise en page : la barre d'outils reste en haut ; les cartes se rangent en colonnes,
// comme sur la feuille imprimée, pour en montrer le plus possible sans défiler.
import {
  Alert, Badge, Box, Button, Card, Group, Loader, Modal, Popover, Progress as Bar, Radio, ScrollArea,
  SegmentedControl, Select, Stack, Switch, Table, Tabs, Text, Textarea, TextInput, ThemeIcon, Title, Tooltip,
} from '@mantine/core'
import { notifications } from '@mantine/notifications'
import { AlertTriangle, Check, CheckCircle2, RotateCcw, Rocket, Sparkles, X } from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../../api'
import ExercisePrintPreview, { type PrintableExercise } from '../../components/ExercisePrintPreview'
import MathText from '../../components/MathText'
import { fmtPoints, formatLabel, SOURCE_LABEL, type Sujet } from './types'
import { count } from '../../utils/plural'

type ErrorEntry = { key: string; trigger: string; code: string; label: string; text: string }
type PreviewItem = {
  n: number; role_label: string; source: 'bank' | 'new' | 'adapt'; exercise_id: string | null; codes: string[]
  response_type: string; level: number; points?: number | string; status?: string; replaced?: string
  fill?: boolean; rewrite_failed?: string; editable?: boolean; errors?: ErrorEntry[]; bareme?: number
  guides?: string[]; relu?: boolean; twins: (PrintableExercise & { id: string })[]
}
type Preview = {
  id: string; status: string; title: string; kind: string
  versions: { key: string; label: string; levels: [number, number]; items: PreviewItem[] }[]
  warnings: string[]; consigne_non_suivie: string[]
  progress: { step?: string; message?: string; log?: { at: string; step: string; message: string }[]; retry_at?: string | null; engine?: string }
  error_message: string | null
}
type Editable = { statement: string; jeux: Record<string, string | number>[]; texts: { path: string; text: string; code: string; label: string }[] }
type Done = { published: number; assessments: string[]; git: { git: boolean; pending: number; error?: string } }

const PIPE = [
  ['file', 'En file d’attente'], ['redaction', 'Grandes cartes (1er appel)'], ['verification', 'Vérification des maths et du contrat'],
  ['rendu', 'Mise en page et place restante'], ['comblement', 'Comblement : banque, puis petites cartes'],
  ['goldfish', 'Lecture par un élève sans contexte'], ['relecture', 'Relecture du sujet'], ['brouillons', 'Écriture des cartes'],
  ['pret', 'Prêt'],
] as const
const VIEWS = [['eleve', 'Imprimé'], ['reponses', 'Réponses attendues'], ['micro', 'Micro-corrections'], ['erreurs', 'Erreurs reconnues']] as const
const ACTIVE = ['queued', 'writing', 'paused']
const FILL = { flex: 1, minHeight: 0, minWidth: 0, display: 'flex', flexDirection: 'column' } as const

function Progress({ sujet }: { sujet: Sujet }) {
  const current = Math.max(0, PIPE.findIndex(([k]) => k === sujet.progress.step))
  const paused = sujet.status === 'paused'
  const log = sujet.progress.log ?? []
  return (
    <Group align="stretch" gap="lg" wrap="nowrap" style={{ flex: 1, minHeight: 0 }}>
      <Stack gap="sm" w={420} style={{ flexShrink: 0 }}>
        <div>
          <Title order={3}>{paused ? 'En pause' : 'Rédaction en cours'}</Title>
          <Text size="sm" c="dimmed">
            {paused
              ? `Quota atteint sur tous les moteurs : reprise automatique${sujet.progress.retry_at ? ` vers ${new Date(sujet.progress.retry_at).toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit' })}` : ''}. Le travail déjà fait est gardé.`
              : 'Vous pouvez fermer cette fenêtre : le sujet se rouvre depuis la liste des sujets dès qu’il est prêt.'}
          </Text>
        </div>
        <Bar value={((current + 1) / PIPE.length) * 100} size="sm" radius="xl" animated={!paused} color={paused ? 'yellow' : 'indigo'} />
        {sujet.queue_position ? <Badge color="yellow" variant="light">{sujet.queue_position} sujet{sujet.queue_position > 1 ? 's' : ''} avant le vôtre</Badge> : null}
        <Stack gap={2}>
          {PIPE.map(([k, label], i) => (
            <Group key={k} gap="sm" wrap="nowrap" px={8} py={5} style={{
              borderRadius: 6, background: i === current ? 'var(--mantine-color-indigo-light)' : undefined }}>
              <ThemeIcon size={20} radius="xl" variant={i < current ? 'filled' : 'default'} color={i < current ? 'green' : 'indigo'}>
                {i < current ? <Check size={12} /> : i === current && !paused ? <Loader size={11} /> : null}
              </ThemeIcon>
              <Text size="sm" fw={i === current ? 650 : 400} c={i > current ? 'dimmed' : undefined}>{label}</Text>
            </Group>
          ))}
        </Stack>
      </Stack>
      <Card withBorder padding="sm" radius="md" style={FILL}>
        <Group justify="space-between" mb={6}>
          <Text size="sm" fw={650}>Journal</Text>
          {sujet.progress.engine && <Badge variant="light" size="sm">moteur {sujet.progress.engine}</Badge>}
        </Group>
        <ScrollArea style={{ flex: 1 }} type="auto">
          {log.length === 0 && <Text size="xs" c="dimmed">{sujet.progress.message ?? 'En attente du moteur…'}</Text>}
          {log.map((l, i) => (
            <Text key={i} size="xs" ff="monospace" c={i === log.length - 1 ? undefined : 'dimmed'}>{l.at} {l.message}</Text>
          ))}
        </ScrollArea>
      </Card>
    </Group>
  )
}

export default function SujetPreview({ sujetId, classes = [], onDone }: {
  sujetId: string; classes?: { id: string; name: string }[]; onDone: () => void
}) {
  const [sujet, setSujet] = useState<Sujet | null>(null)
  const [preview, setPreview] = useState<Preview | null>(null)
  const [view, setView] = useState<string>('eleve')
  const [version, setVersion] = useState(0)
  const [twin, setTwin] = useState(0)
  const [guides, setGuides] = useState(true)
  const [selected, setSelected] = useState<number | null>(null)
  const [trying, setTrying] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState(false)
  const [confirm, setConfirm] = useState(false)
  const [dates, setDates] = useState<Record<string, string>>({})
  const [done, setDone] = useState<Done | null>(null)
  const status = useRef<string | null>(null)

  const loadPreview = useCallback(() => api.get<Preview>(`/api/sujets/${sujetId}/preview`).then(setPreview), [sujetId])
  const tick = useCallback(async () => {
    try {
      const x = await api.get<Sujet>(`/api/sujets/${sujetId}`)
      const before = status.current
      status.current = x.status
      setSujet(x)
      // l'aperçu se charge à l'arrivée, puis quand la rédaction se termine
      if (!ACTIVE.includes(x.status) && (before === null || ACTIVE.includes(before))) await loadPreview()
    } catch (e) { notifications.show({ color: 'red', message: (e as Error).message }) }
  }, [sujetId, loadPreview])
  useEffect(() => {
    status.current = null
    tick()
    const t = setInterval(() => { if (status.current && ACTIVE.includes(status.current)) tick() }, 3000)
    return () => clearInterval(t)
  }, [tick])

  if (!sujet) return <Box p="xl"><Loader /></Box>
  if (ACTIVE.includes(sujet.status)) return <Progress sujet={sujet} />
  if (sujet.status === 'failed') return (
    <Stack p="md" maw={720} gap="sm">
      <Alert color="red" title="La rédaction a échoué" icon={<AlertTriangle size={16} />}>{sujet.error_message}</Alert>
      <Text size="sm">Le plan et les cartes déjà écrites sont gardés : relancez, la rédaction reprend à sa dernière étape.</Text>
      <Group><Button leftSection={<RotateCcw size={16} />} loading={busy} onClick={async () => {
        setBusy(true)
        try { await api.post(`/api/sujets/${sujetId}/retry`); await tick() }
        catch (e) { notifications.show({ color: 'red', message: (e as Error).message }) } finally { setBusy(false) }
      }}>Relancer la rédaction</Button></Group>
    </Stack>
  )
  if (done) return (
    <Stack p="xl" gap="md" maw={720}>
      <Group><ThemeIcon color="green" size={36} radius="xl"><CheckCircle2 size={20} /></ThemeIcon><Title order={3}>C’est prêt</Title></Group>
      <Text>{done.assessments.length} passation{done.assessments.length > 1 ? 's' : ''} en file de génération : les copies apparaissent dans la liste des sujets, prêtes à imprimer.</Text>
      <Text size="sm">{done.published ? `${count(done.published, 'carte(s) publiée(s)')} dans la banque commune, avec le badge « publiée par un professeur ».` : 'Aucune carte nouvelle : tout venait de la banque.'}</Text>
      <Text size="sm" c="dimmed">{done.git.git ? (done.git.pending ? `Envoi dans git en attente (${done.git.error || 'réessai automatique'}).` : 'Envoyé dans le dépôt git de la banque.')
        : 'Banque locale : publiée par le prochain commit du centre.'} La demande libre n’est jamais publiée.</Text>
      <Group><Button onClick={onDone}>Fermer</Button></Group>
    </Stack>
  )
  if (!preview) return <Box p="xl"><Loader /></Box>

  const v = preview.versions[Math.min(version, preview.versions.length - 1)]
  const sel = v?.items.find((it) => it.n === selected) ?? null
  const readonly = preview.status !== 'ready'
  const alerts = [...preview.warnings, ...preview.consigne_non_suivie.map((x) => `Demande non suivie : ${x}`)]
  const passClasses = (sujet.class_ids ?? []).map((id) => ({ id, name: classes.find((c) => c.id === id)?.name ?? 'Classe' }))
  const total = (v?.items ?? []).reduce((n, it) => n + (typeof it.points === 'number' ? it.points : 0), 0)

  async function validate() {
    setBusy(true)
    try {
      const clean = Object.fromEntries(Object.entries(dates).filter(([, d]) => d))
      setDone(await api.post<Done>(`/api/sujets/${sujetId}/validate`, { dates: clean }))
      setConfirm(false)
    } catch (e) { notifications.show({ color: 'red', message: (e as Error).message }) } finally { setBusy(false) }
  }

  return (
    <Box style={FILL}>
      <Group gap="sm" pb={8} wrap="nowrap" style={{ borderBottom: '1px solid var(--mantine-color-default-border)' }}>
        <SegmentedControl size="xs" value={view} onChange={setView} data={VIEWS.map(([value, label]) => ({ value, label }))} />
        {preview.versions.length > 1 && (
          <Select size="xs" w={180} value={String(version)} allowDeselect={false} onChange={(x) => { setVersion(Number(x)); setSelected(null) }}
            data={preview.versions.map((x, i) => ({ value: String(i), label: `${x.label} (${x.levels[0]}–${x.levels[1]})` }))} />
        )}
        <Tooltip label="Les jumelles : mêmes questions, autres valeurs, données aux voisins">
          <SegmentedControl size="xs" value={String(twin)} onChange={(x) => setTwin(Number(x))} data={['0', '1', '2', '3'].map((x) => ({ value: x, label: `J${Number(x) + 1}` }))} />
        </Tooltip>
        <Switch size="xs" label="Guides" checked={guides} onChange={(e) => setGuides(e.currentTarget.checked)} />
        {alerts.length > 0 && (
          <Popover width={460} position="bottom" withArrow shadow="md">
            <Popover.Target>
              <Button size="xs" variant="light" color="orange" leftSection={<AlertTriangle size={14} />}>
                {alerts.length} remarque{alerts.length > 1 ? 's' : ''}</Button>
            </Popover.Target>
            <Popover.Dropdown>
              <ScrollArea.Autosize mah={320}><Stack gap={6}>{alerts.map((w) => <Text key={w} size="xs">{w}</Text>)}</Stack></ScrollArea.Autosize>
            </Popover.Dropdown>
          </Popover>
        )}
        <Box style={{ flex: 1 }} />
        <Text size="xs" c="dimmed" style={{ whiteSpace: 'nowrap' }}>{v?.items.length ?? 0} cartes{total ? ` · ${fmtPoints(total)} pts` : ''}</Text>
        {!readonly && <Button leftSection={<Rocket size={16} />} color="grape" onClick={() => setConfirm(true)}>Valider et générer les copies</Button>}
        {readonly && <Badge color="green" size="lg" variant="light">Publié</Badge>}
      </Group>
      <Group align="stretch" wrap="nowrap" gap="md" pt="sm" style={{ flex: 1, minHeight: 0 }}>
        <ScrollArea style={{ flex: 1, minWidth: 0 }} type="auto" onClick={() => setSelected(null)}>
          <Box p="sm" style={{ columnWidth: 300, columnGap: 14, background: 'var(--mantine-color-default-hover)', borderRadius: 8, minHeight: '100%' }}>
            {v?.items.map((it) => {
              const card = it.twins[Math.min(twin, it.twins.length - 1)]
              const t = trying[`${version}:${it.n}`]
              const tried = it.errors?.find((e) => e.key === t)
              return (
                <Card key={it.n} withBorder padding="xs" radius="md" mb={14}
                  onClick={(e) => { e.stopPropagation(); setSelected(it.n) }}
                  style={{ breakInside: 'avoid', cursor: 'pointer', outline: selected === it.n ? '2px solid var(--mantine-color-indigo-filled)' : undefined }}>
                  <Group justify="space-between" mb={4} wrap="nowrap" gap={6}>
                    <Group gap={6} wrap="nowrap" style={{ minWidth: 0 }}>
                      <Text fw={700} size="sm" truncate>{it.n}. {it.role_label}</Text>
                      <Badge size="xs" variant="light" color={SOURCE_LABEL[it.source].color}>{it.source === 'bank' ? (it.relu ? 'banque · relue' : 'banque') : it.source === 'adapt' ? 'adaptée' : 'nouvelle'}</Badge>
                      {it.replaced && <Tooltip label={it.replaced}><Badge size="xs" color="orange" variant="light">remplacée</Badge></Tooltip>}
                      {it.rewrite_failed && <Tooltip label={it.rewrite_failed}><Badge size="xs" color="red" variant="light">réécriture refusée</Badge></Tooltip>}
                    </Group>
                    <Text size="xs" c="dimmed" style={{ whiteSpace: 'nowrap' }}>{fmtPoints(it.points ?? it.bareme)} pt</Text>
                  </Group>
                  {card ? <ExercisePrintPreview exercise={card} guides={guides} showAnswers={view === 'reponses' || !!tried} maxWidth={null} />
                    : <Alert color="orange" p="xs">Carte indisponible</Alert>}
                  {tried && (
                    <Box mt={6} pt={6} style={{ borderTop: '1px dashed var(--mantine-color-red-3)' }}>
                      <Text size="xs" c="dimmed">L’élève : <MathText text={tried.trigger} size="xs" />{tried.label ? ` (${tried.label})` : ''}</Text>
                      <Text size="sm" c="red.7"><MathText text={tried.text} size="sm" /></Text>
                    </Box>
                  )}
                  {view === 'micro' && !tried && (it.errors ?? []).map((e) => (
                    <Box key={e.key} mt={4} pt={2} style={{ borderTop: '1px dashed var(--mantine-color-red-3)' }}>
                      <Text size="xs" c="dimmed">si <MathText text={e.trigger} size="xs" /> :</Text>
                      <Text size="xs" c="red.7"><MathText text={e.text} size="xs" /></Text>
                    </Box>
                  ))}
                  {view === 'erreurs' && (
                    <Group gap={4} mt={6}>{(it.errors ?? []).filter((e) => e.code).map((e) => (
                      <Tooltip key={e.key} label={<MathText text={e.trigger} size="xs" />}><Badge size="xs" color="red" variant="outline">{e.label || e.code}</Badge></Tooltip>
                    ))}{!(it.errors ?? []).some((e) => e.code) && <Text size="xs" c="dimmed">Aucune erreur type déclarée.</Text>}</Group>
                  )}
                </Card>
              )
            })}
          </Box>
        </ScrollArea>
        {sel ? (
          <Sidebar key={`${version}:${sel.n}`} sujetId={sujetId} version={version} item={sel} readonly={readonly}
            trying={trying[`${version}:${sel.n}`] || ''} onTry={(k) => setTrying({ ...trying, [`${version}:${sel.n}`]: k })}
            onClose={() => setSelected(null)}
            onChanged={(p) => { if (p) setPreview(p); else tick() }} />
        ) : (
          <Card withBorder padding="md" radius="md" w={260} style={{ flexShrink: 0 }} bg="var(--mantine-color-default-hover)">
            <Text fw={650} size="sm" mb={4}>Relire avant de valider</Text>
            <Text size="xs" c="dimmed" lh={1.45}>
              Cliquez sur une carte pour l’essayer comme un élève, retoucher son énoncé, ses messages ou ses
              guides, ou demander une nouvelle version à l’IA. Chaque retouche est revérifiée aussitôt.
            </Text>
            <Stack gap={4} mt="sm">
              {VIEWS.map(([k, label]) => (
                <Text key={k} size="xs" c={view === k ? undefined : 'dimmed'} fw={view === k ? 650 : 400}>
                  {label} · {k === 'eleve' ? 'la copie telle qu’imprimée' : k === 'reponses' ? 'ce que le correcteur attend'
                    : k === 'micro' ? 'le message imprimé pour chaque erreur' : 'les erreurs que la correction reconnaît'}
                </Text>
              ))}
            </Stack>
          </Card>
        )}
      </Group>

      <Modal opened={confirm} onClose={() => setConfirm(false)} title="Valider le sujet" size="md">
        <Stack gap="sm">
          <Text size="sm">Les cartes écrites pour ce sujet sont publiées pour tous les professeurs, puis une passation est créée par classe et ses copies sont générées.</Text>
          {passClasses.length > 0 && (
            <Stack gap={6}>
              <Text size="sm" fw={600}>Date de passation <Text span size="xs" c="dimmed" fw={400}>· facultative</Text></Text>
              {passClasses.map((c) => (
                <Group key={c.id} justify="space-between" wrap="nowrap">
                  <Text size="sm">{c.name}</Text>
                  <TextInput type="date" size="xs" w={170} value={dates[c.id] ?? ''}
                    onChange={(e) => setDates({ ...dates, [c.id]: e.currentTarget.value })} />
                </Group>
              ))}
            </Stack>
          )}
          <Group justify="flex-end" mt="xs">
            <Button variant="default" onClick={() => setConfirm(false)}>Annuler</Button>
            <Button color="grape" leftSection={<Rocket size={16} />} loading={busy} onClick={validate}>Valider et générer</Button>
          </Group>
        </Stack>
      </Modal>
    </Box>
  )
}

function Sidebar({ sujetId, version, item, readonly, trying, onTry, onClose, onChanged }: {
  sujetId: string; version: number; item: PreviewItem; readonly: boolean; trying: string
  onTry: (key: string) => void; onClose: () => void; onChanged: (p: Preview | null) => void
}) {
  const [tab, setTab] = useState<string | null>('essai')
  const [edit, setEdit] = useState<Editable | null>(null)
  const [draft, setDraft] = useState<Editable | null>(null)
  const [errors, setErrors] = useState<string[]>([])
  const [saving, setSaving] = useState(false)
  const [ask, setAsk] = useState('')
  useEffect(() => {
    if (!item.editable) return
    api.get<Editable>(`/api/sujets/${sujetId}/items/${version}/${item.n}/edit`)
      .then((x) => { setEdit(x); setDraft(JSON.parse(JSON.stringify(x))) }).catch(() => setEdit(null))
  }, [sujetId, version, item.n, item.editable, item.exercise_id])

  async function save() {
    if (!draft || !edit) return
    setSaving(true); setErrors([])
    const texts: Record<string, string> = {}
    draft.texts.forEach((t, i) => { if (t.text !== edit.texts[i]?.text) texts[t.path] = t.text })
    try {
      const p = await api.patch<Preview>(`/api/sujets/${sujetId}/items/${version}/${item.n}`, {
        statement: draft.statement !== edit.statement ? draft.statement : undefined,
        jeux: JSON.stringify(draft.jeux) !== JSON.stringify(edit.jeux) ? draft.jeux : undefined, texts,
      })
      onChanged(p)
      notifications.show({ color: 'green', message: 'Retouche vérifiée et enregistrée' })
    } catch (e) {
      let list = [(e as Error).message]
      try {
        const detail = JSON.parse((e as Error).message)
        if (Array.isArray(detail?.errors)) list = detail.errors
      } catch { /* message simple */ }
      setErrors(list)
    } finally { setSaving(false) }
  }
  async function askIA() {
    try {
      await api.post(`/api/sujets/${sujetId}/items/${version}/${item.n}/ask`, { instruction: ask })
      notifications.show({ color: 'blue', message: 'Réécriture en cours : la carte se met à jour dans un instant' })
      onChanged(null)
    } catch (e) { notifications.show({ color: 'red', message: (e as Error).message }) }
  }

  const keys = draft?.jeux[0] ? Object.keys(draft.jeux[0]) : []
  const locked = !item.editable && (
    <Alert color="blue" p="xs" mb="sm"><Text size="xs">{readonly ? 'Sujet publié : plus de retouche.'
      : 'Carte de la banque : la retoucher crée une nouvelle version. Passez par l’onglet IA (« adapter »), ou remplacez-la au plan.'}</Text></Alert>
  )
  const saveButton = draft && !readonly && <Button size="xs" onClick={save} loading={saving}>Vérifier et enregistrer</Button>
  return (
    <Card withBorder padding={0} radius="md" w={400} style={{ flexShrink: 0, display: 'flex', flexDirection: 'column', minHeight: 0 }}>
      <Group justify="space-between" wrap="nowrap" p="sm" pb={6}>
        <div style={{ minWidth: 0 }}>
          <Text fw={700} truncate>{item.n}. {item.role_label}</Text>
          <Group gap={4} mt={2}>
            <Badge size="xs" variant="light" color={SOURCE_LABEL[item.source].color}>{SOURCE_LABEL[item.source].label}</Badge>
            <Badge size="xs" variant="light" color="gray">{item.codes.join(', ')}</Badge>
            <Badge size="xs" variant="light" color="gray">{formatLabel(item.response_type)}</Badge>
          </Group>
        </div>
        <Button size="compact-sm" variant="subtle" color="gray" onClick={onClose} aria-label="Fermer"><X size={16} /></Button>
      </Group>
      <Tabs value={tab} onChange={setTab} style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column' }}
        styles={{ tab: { padding: '8px 10px', fontSize: 'var(--mantine-font-size-sm)' } }}>
        <Tabs.List px={4} style={{ flexWrap: 'nowrap' }}>
          <Tabs.Tab value="essai">Essayer</Tabs.Tab><Tabs.Tab value="enonce">Énoncé</Tabs.Tab>
          <Tabs.Tab value="messages">Messages</Tabs.Tab><Tabs.Tab value="guides">Guides</Tabs.Tab>
          <Tabs.Tab value="ia">IA</Tabs.Tab>
        </Tabs.List>
        <ScrollArea style={{ flex: 1 }} type="auto">
          <Box p="sm">
            {errors.length > 0 && <Alert color="red" p="xs" mb="sm" title="Retouche refusée">{errors.map((x) => <Text key={x} size="xs">{x}</Text>)}</Alert>}
            <Tabs.Panel value="essai">
              <Text size="xs" c="dimmed" mb={6}>Choisissez une réponse d’élève : la carte montre la réponse attendue et la micro-correction imprimée.</Text>
              <Radio.Group value={trying} onChange={onTry}>
                <Stack gap={6}>
                  <Radio size="xs" value="" label="Réponse juste" />
                  {(item.errors ?? []).map((e) => <Radio key={e.key} size="xs" value={e.key}
                    label={<Text span size="xs"><MathText text={e.trigger} size="xs" />{e.label ? <Text span size="xs" c="dimmed"> · {e.label}</Text> : null}</Text>} />)}
                </Stack>
              </Radio.Group>
              {!(item.errors ?? []).length && <Text size="xs" c="dimmed" mt="xs">Aucune erreur prévue sur cette carte.</Text>}
            </Tabs.Panel>
            <Tabs.Panel value="enonce">
              {locked}
              {item.editable && !draft && <Loader size="sm" />}
              {draft && <Stack gap="sm">
                <Textarea label="Énoncé" autosize minRows={3} maxRows={10} value={draft.statement} readOnly={readonly}
                  description="Les « <<a>> » prennent les valeurs de chaque jumelle ; « <<a*b>> » est calculé."
                  onChange={(e) => setDraft({ ...draft, statement: e.currentTarget.value })} />
                {keys.length > 0 && <div>
                  <Text size="sm" fw={600}>Jeux de valeurs (jumelles)</Text>
                  <Table fz="xs"><Table.Thead><Table.Tr><Table.Th />{keys.map((k) => <Table.Th key={k}>{k}</Table.Th>)}</Table.Tr></Table.Thead>
                    <Table.Tbody>{draft.jeux.map((j, i) => (
                      <Table.Tr key={i}><Table.Td>J{i + 1}</Table.Td>{keys.map((k) => (
                        <Table.Td key={k}><TextInput size="xs" w={64} value={String(j[k] ?? '')} readOnly={readonly}
                          onChange={(e) => {
                            const raw = e.currentTarget.value
                            const val: string | number = raw.trim() !== '' && !Number.isNaN(Number(raw)) ? Number(raw) : raw
                            const jeux = draft.jeux.map((x, xi) => (xi === i ? { ...x, [k]: val } : x))
                            setDraft({ ...draft, jeux })
                          }} /></Table.Td>))}</Table.Tr>
                    ))}</Table.Tbody></Table>
                  <Text size="xs" c="dimmed">Chaque jeu est recalculé (SymPy) : un jeu impossible ou en double est refusé.</Text>
                </div>}
                {saveButton}
              </Stack>}
            </Tabs.Panel>
            <Tabs.Panel value="messages">
              {locked}
              {draft && <Stack gap="sm">
                {draft.texts.filter((t) => !t.path.includes('guides')).map((t) => {
                  const i = draft.texts.indexOf(t)
                  const len = t.text.length
                  return (
                    <Textarea key={t.path} size="xs" autosize minRows={2} label={t.label || t.path.split('.').slice(-2).join(' › ')}
                      value={t.text} readOnly={readonly} onChange={(e) => {
                        const texts = draft.texts.map((x, xi) => (xi === i ? { ...x, text: e.currentTarget.value } : x))
                        setDraft({ ...draft, texts })
                      }}
                      description={<Group gap={6} component="span"><span>{len} caractères</span>
                        <Badge size="xs" component="span" color={len <= 100 ? 'green' : len <= 200 ? 'orange' : 'red'} variant="light">
                          {len <= 100 ? 'tient sur la bande' : len <= 200 ? 'deux lignes et plus' : 'trop long'}</Badge></Group>} />
                  )
                })}
                {saveButton}
              </Stack>}
            </Tabs.Panel>
            <Tabs.Panel value="guides">
              <Stack gap="sm">
                {(item.guides ?? []).length === 0 && <Text size="xs" c="dimmed">Aucun guide sur cette carte.</Text>}
                {draft ? draft.texts.filter((t) => t.path.includes('guides')).map((t) => {
                  const i = draft.texts.indexOf(t)
                  return <Textarea key={t.path} size="xs" autosize minRows={2} label="Guide" value={t.text} readOnly={readonly}
                    onChange={(e) => setDraft({ ...draft, texts: draft.texts.map((x, xi) => (xi === i ? { ...x, text: e.currentTarget.value } : x)) })} />
                }) : (item.guides ?? []).map((g) => <Card key={g} withBorder padding="xs" bg="yellow.0"><MathText text={g} size="xs" /></Card>)}
                <Text size="xs" c="dimmed">Un même guide n’est imprimé qu’une fois par copie ; les élèves les plus à l’aise ne le reçoivent pas (curseur des réglages).</Text>
                {draft && draft.texts.some((t) => t.path.includes('guides')) && saveButton}
              </Stack>
            </Tabs.Panel>
            <Tabs.Panel value="ia">
              <Stack gap="sm">
                <Group gap={4}>{['plus court', 'plus facile', 'plus difficile', 'autre contexte', 'sans contexte'].map((c) => (
                  <Button key={c} size="compact-xs" variant="default" radius="xl" onClick={() => setAsk(c)}>{c}</Button>))}</Group>
                <Textarea size="xs" autosize minRows={3} value={ask} onChange={(e) => setAsk(e.currentTarget.value)}
                  placeholder={item.source === 'bank' ? 'Adapter cette carte : ce qui doit changer…' : 'Ce que la nouvelle version doit changer…'} />
                <Text size="xs" c="dimmed">Un appel, sur cette carte seulement, dans le contexte du sujet. {item.source === 'bank' ? 'Une nouvelle version est créée ; la carte de la banque ne change pas.' : 'Si la réécriture échoue, la carte actuelle est gardée.'}</Text>
                <Button size="xs" color="grape" leftSection={<Sparkles size={14} />} disabled={readonly || ask.trim().length < 2} onClick={askIA}>Demander</Button>
              </Stack>
            </Tabs.Panel>
          </Box>
        </ScrollArea>
      </Tabs>
    </Card>
  )
}
