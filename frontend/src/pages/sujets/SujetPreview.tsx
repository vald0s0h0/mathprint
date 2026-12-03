// Étape 5 de l'assistant : la rédaction en tâche de fond, puis l'aperçu et les retouches
// (décisions 7, 14, 19, 48, 78). Quatre vues : imprimé, réponses attendues,
// micro-corrections, erreurs reconnues. Un clic sur une carte ouvre la barre latérale :
// « Essayer comme un élève », énoncé et jeux de valeurs, messages, guides, demande à l'IA.
// Chaque retouche est revérifiée par la forge ; une retouche fausse est refusée.
import {
  Alert, Badge, Box, Button, Card, Group, Loader, Radio, ScrollArea, SegmentedControl, Select, Stack,
  Switch, Table, Tabs, Text, Textarea, TextInput, ThemeIcon, Title, Tooltip,
} from '@mantine/core'
import { notifications } from '@mantine/notifications'
import { AlertTriangle, Check, CheckCircle2, Rocket, Sparkles, X } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { api } from '../../api'
import ExercisePrintPreview, { type PrintableExercise } from '../../components/ExercisePrintPreview'
import MathText from '../../components/MathText'
import { SOURCE_LABEL, type Sujet } from './types'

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

const PIPE = [
  ['file', 'En file d’attente'], ['redaction', 'Grandes cartes (1er appel)'], ['verification', 'Vérification des maths et du contrat'],
  ['rendu', 'Mise en page et place restante'], ['comblement', 'Comblement : banque, puis petites cartes'],
  ['goldfish', 'Lecture par un élève sans contexte'], ['relecture', 'Relecture du sujet'], ['brouillons', 'Écriture des cartes'],
  ['pret', 'Prêt'],
] as const
const VIEWS = [['eleve', 'Imprimé'], ['reponses', 'Réponses attendues'], ['micro', 'Micro-corrections'], ['erreurs', 'Erreurs reconnues']] as const

function Progress({ sujet }: { sujet: Sujet }) {
  const current = PIPE.findIndex(([k]) => k === sujet.progress.step)
  return (
    <Group align="flex-start" gap="xl" wrap="wrap" p="md">
      <Stack gap="xs" style={{ flex: 1, minWidth: 300, maxWidth: 560 }}>
        <Title order={3}>{sujet.status === 'paused' ? 'En pause' : 'Rédaction en cours'}</Title>
        <Text size="sm" c="dimmed">
          {sujet.status === 'paused'
            ? `Quota atteint sur tous les moteurs : reprise automatique${sujet.progress.retry_at ? ` vers ${new Date(sujet.progress.retry_at).toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit' })}` : ''}. Le travail déjà fait est gardé.`
            : 'Vous pouvez fermer cette fenêtre : le sujet se rouvre depuis la liste des sujets dès qu’il est prêt.'}
        </Text>
        {sujet.queue_position ? <Badge color="yellow" variant="light">{sujet.queue_position} sujet{sujet.queue_position > 1 ? 's' : ''} avant le vôtre</Badge> : null}
        {PIPE.map(([k, label], i) => (
          <Group key={k} gap="sm" wrap="nowrap" p={8} style={{
            borderRadius: 8, border: '1px solid var(--mantine-color-default-border)',
            background: i === current ? 'var(--mantine-color-indigo-light)' : undefined }}>
            <ThemeIcon size={22} radius="xl" variant={i < current ? 'filled' : 'default'} color={i < current ? 'green' : 'indigo'}>
              {i < current ? <Check size={13} /> : i === current ? <Loader size={12} /> : null}
            </ThemeIcon>
            <Text size="sm">{label}</Text>
          </Group>
        ))}
      </Stack>
      <Card withBorder padding="sm" style={{ flex: 1, minWidth: 280, maxWidth: 520 }}>
        <Text size="xs" fw={600} mb={4}>Journal{sujet.progress.engine ? ` · moteur ${sujet.progress.engine}` : ''}</Text>
        <ScrollArea h={300}>
          {(sujet.progress.log ?? []).map((l, i) => (
            <Text key={i} size="xs" ff="monospace" c="dimmed">{l.at} {l.message}</Text>
          ))}
        </ScrollArea>
      </Card>
    </Group>
  )
}

export default function SujetPreview({ sujetId, onDone }: { sujetId: string; onDone: () => void }) {
  const [sujet, setSujet] = useState<Sujet | null>(null)
  const [preview, setPreview] = useState<Preview | null>(null)
  const [view, setView] = useState<string>('eleve')
  const [version, setVersion] = useState(0)
  const [twin, setTwin] = useState(0)
  const [guides, setGuides] = useState(true)
  const [selected, setSelected] = useState<number | null>(null)
  const [trying, setTrying] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState(false)
  const [done, setDone] = useState<{ published: number; assessments: string[]; git: { git: boolean; pending: number; error?: string } } | null>(null)

  const loadPreview = useCallback(() => api.get<Preview>(`/api/sujets/${sujetId}/preview`).then(setPreview), [sujetId])
  useEffect(() => {
    let stop = false
    const tick = async () => {
      try {
        const x = await api.get<Sujet>(`/api/sujets/${sujetId}`)
        if (stop) return
        setSujet(x)
        if (['ready', 'published', 'failed'].includes(x.status)) await loadPreview()
      } catch (e) { notifications.show({ color: 'red', message: (e as Error).message }) }
    }
    tick()
    const t = setInterval(() => {
      setSujet((cur) => { if (!cur || ['queued', 'writing', 'paused'].includes(cur.status)) tick(); return cur })
    }, 3000)
    return () => { stop = true; clearInterval(t) }
  }, [sujetId, loadPreview])

  if (!sujet) return <Box p="xl"><Loader /></Box>
  if (['queued', 'writing', 'paused'].includes(sujet.status)) return <ScrollArea style={{ flex: 1 }}><Progress sujet={sujet} /></ScrollArea>
  if (sujet.status === 'failed') return (
    <Alert color="red" m="md" title="La rédaction a échoué">{sujet.error_message}
      <Text size="sm" mt="xs">Le plan est gardé : rouvrez l'assistant pour relancer, ou composez avec la banque.</Text></Alert>)
  if (done) return (
    <Stack p="xl" gap="md" maw={720}>
      <Group><ThemeIcon color="green" size={36} radius="xl"><CheckCircle2 size={20} /></ThemeIcon><Title order={3}>C'est prêt</Title></Group>
      <Text>{done.assessments.length} passation{done.assessments.length > 1 ? 's' : ''} en file de génération : les copies apparaissent dans la liste des sujets, prêtes à imprimer.</Text>
      <Text size="sm">{done.published ? `${done.published} carte(s) publiée(s) dans la banque commune, avec le badge « publié par un professeur ».` : 'Aucune carte nouvelle : tout venait de la banque.'}</Text>
      <Text size="sm" c="dimmed">{done.git.git ? (done.git.pending ? `Envoi dans git en attente (${done.git.error || 'réessai automatique'}).` : 'Envoyé dans le dépôt git de la banque.')
        : 'Banque locale : publiée par le prochain commit du centre.'} La consigne libre n'est jamais publiée.</Text>
      <Group><Button onClick={onDone}>Fermer</Button></Group>
    </Stack>
  )
  if (!preview) return <Box p="xl"><Loader /></Box>

  const v = preview.versions[Math.min(version, preview.versions.length - 1)]
  const sel = v?.items.find((it) => it.n === selected) ?? null
  const readonly = preview.status !== 'ready'

  async function validate() {
    setBusy(true)
    try { setDone(await api.post(`/api/sujets/${sujetId}/validate`, {})) }
    catch (e) { notifications.show({ color: 'red', message: (e as Error).message }) } finally { setBusy(false) }
  }

  return (
    <Box style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column' }}>
      <Group gap="sm" py={6} wrap="wrap">
        <SegmentedControl size="xs" value={view} onChange={setView} data={VIEWS.map(([value, label]) => ({ value, label }))} />
        {preview.versions.length > 1 && (
          <Select size="xs" w={190} value={String(version)} onChange={(x) => { setVersion(Number(x)); setSelected(null) }}
            data={preview.versions.map((x, i) => ({ value: String(i), label: `${x.label} (${x.levels[0]}–${x.levels[1]})` }))} />
        )}
        <Group gap={4}><Text size="xs">Jumelle</Text>
          <SegmentedControl size="xs" value={String(twin)} onChange={(x) => setTwin(Number(x))} data={['0', '1', '2', '3'].map((x) => ({ value: x, label: `J${Number(x) + 1}` }))} /></Group>
        <Switch size="xs" label="Avec les guides" checked={guides} onChange={(e) => setGuides(e.currentTarget.checked)} />
        <Box style={{ flex: 1 }} />
        {!readonly && <Button leftSection={<Rocket size={16} />} color="grape" loading={busy} onClick={validate}>Valider et générer les copies</Button>}
        {readonly && <Badge color="green">Publié</Badge>}
      </Group>
      {(preview.warnings.length > 0 || preview.consigne_non_suivie.length > 0) && (
        <Alert color="orange" p="xs" icon={<AlertTriangle size={15} />} mb={6}>
          {[...preview.warnings, ...preview.consigne_non_suivie.map((x) => `Consigne non suivie : ${x}`)].map((w) => <Text key={w} size="xs">{w}</Text>)}
        </Alert>
      )}
      <Group align="flex-start" wrap="nowrap" gap="md" style={{ flex: 1, minHeight: 0 }}>
        <ScrollArea style={{ flex: 1, height: '100%' }} type="auto">
          <Stack gap="md" p="md" style={{ background: 'var(--mantine-color-default-hover)', borderRadius: 8 }} align="center">
            {v?.items.map((it) => {
              const card = it.twins[Math.min(twin, it.twins.length - 1)]
              const t = trying[`${version}:${it.n}`]
              const tried = it.errors?.find((e) => e.key === t)
              return (
                <Card key={it.n} withBorder padding="sm" w="100%" maw={720} onClick={() => setSelected(it.n)}
                  style={{ cursor: 'pointer', outline: selected === it.n ? '2px solid var(--mantine-color-indigo-filled)' : undefined }}>
                  <Group justify="space-between" mb={4} wrap="nowrap">
                    <Group gap={6}>
                      <Text fw={700} size="sm">{it.n}. {it.role_label}</Text>
                      <Badge size="xs" variant="light" color={SOURCE_LABEL[it.source].color}>{it.source === 'bank' ? (it.relu ? 'banque · relu' : 'banque') : SOURCE_LABEL[it.source].label}</Badge>
                      {it.replaced && <Tooltip label={it.replaced}><Badge size="xs" color="orange" variant="light">remplacée</Badge></Tooltip>}
                      {it.rewrite_failed && <Tooltip label={it.rewrite_failed}><Badge size="xs" color="red" variant="light">réécriture refusée</Badge></Tooltip>}
                    </Group>
                    <Text size="xs" c="dimmed">{it.points ?? it.bareme ?? ''} pt</Text>
                  </Group>
                  {card ? <ExercisePrintPreview exercise={card} guides={guides} showAnswers={view === 'reponses' || !!tried} maxWidth={null} />
                    : <Alert color="orange" p="xs">Carte indisponible</Alert>}
                  {tried && (
                    <Box mt={6} p={6} style={{ borderTop: '1px dashed #e7a0a0' }}>
                      <Text size="xs" c="dimmed">L'élève : <MathText text={tried.trigger} size="xs" />{tried.label ? ` (${tried.label})` : ''}</Text>
                      <Text size="sm" c="red.7"><MathText text={tried.text} size="sm" /></Text>
                    </Box>
                  )}
                  {view === 'micro' && !tried && (it.errors ?? []).map((e) => (
                    <Box key={e.key} mt={4} style={{ borderTop: '1px dashed #e7a0a0' }}>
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
          </Stack>
        </ScrollArea>
        {sel && (
          <Sidebar key={`${version}:${sel.n}`} sujetId={sujetId} version={version} item={sel} readonly={readonly}
            trying={trying[`${version}:${sel.n}`] || ''} onTry={(k) => setTrying({ ...trying, [`${version}:${sel.n}`]: k })}
            onClose={() => setSelected(null)}
            onChanged={(p) => { if (p) setPreview(p); else api.get<Sujet>(`/api/sujets/${sujetId}`).then(setSujet) }} />
        )}
      </Group>
    </Box>
  )
}

function Sidebar({ sujetId, version, item, readonly, trying, onTry, onClose, onChanged }: {
  sujetId: string; version: number; item: PreviewItem; readonly: boolean; trying: string
  onTry: (key: string) => void; onClose: () => void; onChanged: (p: Preview | null) => void
}) {
  const [tab, setTab] = useState<string | null>('enonce')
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
  return (
    <Card withBorder padding={0} w={420} style={{ flexShrink: 0, height: '100%', display: 'flex', flexDirection: 'column' }}>
      <Stack gap={6} p="sm" style={{ borderBottom: '1px solid var(--mantine-color-default-border)' }}>
        <Group justify="space-between" wrap="nowrap"><Text fw={650}>{item.n}. {item.role_label}</Text>
          <Button size="compact-xs" variant="subtle" onClick={onClose}><X size={14} /></Button></Group>
        <Group gap={4}>
          <Badge size="xs" variant="light" color={SOURCE_LABEL[item.source].color}>{SOURCE_LABEL[item.source].label}</Badge>
          <Badge size="xs" variant="light">{item.codes.join(', ')}</Badge>
          <Badge size="xs" variant="light">{item.response_type}</Badge>
        </Group>
        <Card withBorder padding="xs" bg="var(--mantine-color-default-hover)">
          <Text size="xs" fw={600}>Essayer comme un élève</Text>
          <Text size="xs" c="dimmed" mb={4}>Choisissez une erreur : la carte montre la réponse attendue et la micro-correction imprimée.</Text>
          <Radio.Group value={trying} onChange={onTry}>
            <Stack gap={4}>
              <Radio size="xs" value="" label="Réponse juste" />
              {(item.errors ?? []).map((e) => <Radio key={e.key} size="xs" value={e.key}
                label={<Text span size="xs"><MathText text={e.trigger} size="xs" />{e.label ? <Text span size="xs" c="dimmed"> · {e.label}</Text> : null}</Text>} />)}
            </Stack>
          </Radio.Group>
        </Card>
      </Stack>
      <Tabs value={tab} onChange={setTab} style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column' }}>
        <Tabs.List>
          <Tabs.Tab value="enonce">Énoncé</Tabs.Tab><Tabs.Tab value="messages">Messages</Tabs.Tab>
          <Tabs.Tab value="guides">Guides</Tabs.Tab><Tabs.Tab value="ia">IA</Tabs.Tab>
        </Tabs.List>
        <ScrollArea style={{ flex: 1 }} p="sm">
          {errors.length > 0 && <Alert color="red" p="xs" mb="sm" title="Retouche refusée">{errors.map((x) => <Text key={x} size="xs">{x}</Text>)}</Alert>}
          {!item.editable && tab !== 'ia' && (
            <Alert color="blue" p="xs">{readonly ? 'Sujet publié : plus de retouche.' : 'Carte de la banque : la retoucher crée une nouvelle version. Utilisez l’onglet IA (« adapter »), ou remplacez-la au plan.'}</Alert>
          )}
          {item.editable && !draft && <Loader size="sm" />}
          <Tabs.Panel value="enonce">
            {draft && <Stack gap="sm">
              <Textarea label="Énoncé" autosize minRows={3} value={draft.statement}
                description="Les « <<a>> » prennent les valeurs de chaque jumelle ; « <<a*b>> » est calculé."
                onChange={(e) => setDraft({ ...draft, statement: e.currentTarget.value })} />
              {keys.length > 0 && <div>
                <Text size="sm" fw={600}>Jeux de valeurs (jumelles)</Text>
                <Table fz="xs"><Table.Thead><Table.Tr><Table.Th />{keys.map((k) => <Table.Th key={k}>{k}</Table.Th>)}</Table.Tr></Table.Thead>
                  <Table.Tbody>{draft.jeux.map((j, i) => (
                    <Table.Tr key={i}><Table.Td>J{i + 1}</Table.Td>{keys.map((k) => (
                      <Table.Td key={k}><TextInput size="xs" w={70} value={String(j[k] ?? '')}
                        onChange={(e) => {
                          const raw = e.currentTarget.value
                          const val: string | number = raw.trim() !== '' && !Number.isNaN(Number(raw)) ? Number(raw) : raw
                          const jeux = draft.jeux.map((x, xi) => (xi === i ? { ...x, [k]: val } : x))
                          setDraft({ ...draft, jeux })
                        }} /></Table.Td>))}</Table.Tr>
                  ))}</Table.Tbody></Table>
                <Text size="xs" c="dimmed">Chaque jeu est recalculé (SymPy) : un jeu impossible ou en double est refusé.</Text>
              </div>}
              <Button size="xs" onClick={save} loading={saving}>Vérifier et enregistrer</Button>
            </Stack>}
          </Tabs.Panel>
          <Tabs.Panel value="messages">
            {draft && <Stack gap="sm">
              {draft.texts.filter((t) => !t.path.includes('guides')).map((t) => {
                const i = draft.texts.indexOf(t)
                const len = t.text.length
                return (
                  <Textarea key={t.path} size="xs" autosize minRows={2} label={t.label || t.path.split('.').slice(-2).join(' › ')}
                    value={t.text} onChange={(e) => {
                      const texts = draft.texts.map((x, xi) => (xi === i ? { ...x, text: e.currentTarget.value } : x))
                      setDraft({ ...draft, texts })
                    }}
                    description={<Group gap={6} component="span"><span>{len} caractères</span>
                      <Badge size="xs" component="span" color={len <= 100 ? 'green' : len <= 200 ? 'orange' : 'red'} variant="light">
                        {len <= 100 ? 'tient sur la bande' : len <= 200 ? 'deux lignes et plus' : 'trop long'}</Badge></Group>} />
                )
              })}
              <Button size="xs" onClick={save} loading={saving}>Vérifier et enregistrer</Button>
            </Stack>}
          </Tabs.Panel>
          <Tabs.Panel value="guides">
            <Stack gap="sm">
              {(item.guides ?? []).length === 0 && <Text size="xs" c="dimmed">Aucun guide sur cette carte.</Text>}
              {draft ? draft.texts.filter((t) => t.path.includes('guides')).map((t) => {
                const i = draft.texts.indexOf(t)
                return <Textarea key={t.path} size="xs" autosize minRows={2} label="Guide" value={t.text}
                  onChange={(e) => setDraft({ ...draft, texts: draft.texts.map((x, xi) => (xi === i ? { ...x, text: e.currentTarget.value } : x)) })} />
              }) : (item.guides ?? []).map((g) => <Card key={g} withBorder padding="xs" bg="yellow.0"><MathText text={g} size="xs" /></Card>)}
              <Alert color="blue" p="xs"><Text size="xs">Un même guide n'est imprimé qu'une fois par copie ; les élèves les plus à l'aise ne le reçoivent pas (curseur des réglages).</Text></Alert>
              {draft && <Button size="xs" onClick={save} loading={saving}>Vérifier et enregistrer</Button>}
            </Stack>
          </Tabs.Panel>
          <Tabs.Panel value="ia">
            <Stack gap="sm">
              <Group gap={4}>{['plus court', 'plus facile', 'plus difficile', 'autre contexte', 'sans contexte'].map((c) => (
                <Button key={c} size="compact-xs" variant="default" radius="xl" onClick={() => setAsk(c)}>{c}</Button>))}</Group>
              <Textarea size="xs" autosize minRows={3} value={ask} onChange={(e) => setAsk(e.currentTarget.value)}
                placeholder={item.source === 'bank' ? 'Adapter cette carte : ce qui doit changer…' : 'Ce que la nouvelle version doit changer…'} />
              <Text size="xs" c="dimmed">Un appel, sur cette carte seulement, dans le contexte du sujet. {item.source === 'bank' ? 'Une nouvelle version est créée ; la carte de la banque ne change pas.' : ''}</Text>
              <Button size="xs" color="grape" leftSection={<Sparkles size={14} />} disabled={readonly || ask.trim().length < 2} onClick={askIA}>Demander</Button>
            </Stack>
          </Tabs.Panel>
        </ScrollArea>
      </Tabs>
    </Card>
  )
}
