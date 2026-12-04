import {
  ActionIcon, Alert, Anchor, Box, Button, Group, Indicator, Kbd, Loader, Modal, Paper,
  ScrollArea, Stack, Text, Textarea, Tooltip,
} from '@mantine/core'
import { useHotkeys } from '@mantine/hooks'
import { ArrowRight, ArrowUp, Check, Sparkles } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { api, ApiError } from '../api'
import { CYCLES, useAppState, type Cycle } from '../state/AppState'

const ENDPOINT = '/api/teacher-assistant'
const PAGE_BY_PATH: Record<string, string> = {
  '/': 'dashboard',
  '/sujets': 'subjects',
  '/banque': 'bank',
  '/corrections': 'corrections',
  '/eleves': 'students',
  '/notes': 'grades',
  '/competences': 'competencies',
  '/parametres': 'settings',
}

type Destination = { url: string; label: string; cycle: Cycle | null }
type Change = { label: string; class_id: string; cycle: Cycle }
type Run = {
  version: number
  status: 'running' | 'ready' | 'failed' | 'applied' | 'refused'
  request: string
  message: string | null
  links: Destination[]
  open: Destination | null
  preview: (Change & { kind: string }) | null
  result: Change | null
  error: string | null
}

export default function TeacherAssistant() {
  const location = useLocation()
  const navigate = useNavigate()
  const { setCycle } = useAppState()
  const [opened, setOpened] = useState(false)
  const [request, setRequest] = useState('')
  const [run, setRun] = useState<Run | null>(null)
  const [busy, setBusy] = useState<'submit' | 'confirm' | null>(null)
  const [unread, setUnread] = useState(false)
  const [error, setError] = useState('')
  const followRun = useRef<number | null>(null)
  const running = run?.status === 'running'

  function open() {
    setUnread(false)
    setOpened(true)
  }

  function close() {
    followRun.current = null
    setOpened(false)
  }

  function go(destination: Destination) {
    if (destination.cycle && CYCLES.includes(destination.cycle)) setCycle(destination.cycle)
    close()
    navigate(destination.url)
  }

  useHotkeys([['mod+K', open]])

  useEffect(() => {
    if (!opened && !running && run !== null) return
    let active = true
    let timer: ReturnType<typeof setTimeout>
    async function poll() {
      if (document.hidden && running) {
        timer = setTimeout(poll, 2500)
        return
      }
      try {
        const latest = await api.get<Run | null>(ENDPOINT)
        if (!active) return
        const finished = running && latest?.status !== 'running'
        setRun(current => current && (!latest || latest.version < current.version
          || (latest.version === current.version && ['applied', 'refused'].includes(current.status)))
          ? current : latest)
        if (finished && !opened) setUnread(true)
        if (latest?.status === 'running') timer = setTimeout(poll, 2500)
      } catch (e) {
        if (!active) return
        if (running) timer = setTimeout(poll, 4000)
        else if (opened) setError((e as Error).message)
      }
    }
    if (running) timer = setTimeout(poll, 2000)
    else void poll()
    return () => { active = false; clearTimeout(timer) }
  }, [opened, running, run?.version])

  useEffect(() => {
    if (!opened || !run || run.status !== 'ready' || followRun.current !== run.version) return
    followRun.current = null
    if (run.open) go(run.open)
  }, [opened, run])

  async function submit() {
    const prompt = request.trim()
    if (!prompt || busy || running) return
    setBusy('submit')
    setError('')
    followRun.current = 0
    try {
      const next = await api.post<Run>(ENDPOINT, {
        request: prompt,
        page: PAGE_BY_PATH[location.pathname] ?? 'dashboard',
      })
      if (followRun.current === 0) followRun.current = next.version
      setRun(next)
      setRequest('')
    } catch (e) {
      setError((e as Error).message)
      if (e instanceof ApiError && e.status === 409) {
        const latest = await api.get<Run | null>(ENDPOINT).catch(() => null)
        if (latest) setRun(latest)
      }
    } finally {
      setBusy(null)
    }
  }

  async function confirm() {
    if (!run?.preview || busy) return
    setBusy('confirm')
    setError('')
    try {
      const next = await api.post<Run>(`${ENDPOINT}/confirm`, { version: run.version })
      setRun(next)
      if (next.result) {
        window.dispatchEvent(new CustomEvent('mathprint:roster-changed', { detail: next.result.class_id }))
      }
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(null)
    }
  }

  const destinations = run?.open && !run.links.some(link => link.url === run.open?.url)
    ? [...run.links, run.open] : run?.links ?? []

  return <>
    <Tooltip label={running ? 'Terra travaille en arrière-plan' : 'Assistant Terra (Ctrl/⌘ + K)'}>
      <Indicator disabled={!unread} size={8} offset={5} withBorder>
        <ActionIcon variant="light" size="lg" color="indigo" onClick={open}
          aria-label={running ? 'Assistant Terra, demande en cours' : 'Ouvrir l’assistant Terra'}>
          {running ? <Loader size={16} /> : <Sparkles size={19} strokeWidth={1.8} />}
        </ActionIcon>
      </Indicator>
    </Tooltip>

    <Modal opened={opened} onClose={close} size={620} radius="lg" padding="lg" yOffset="12dvh"
      overlayProps={{ backgroundOpacity: 0.45, blur: 3 }}
      closeButtonProps={{ 'aria-label': 'Fermer l’assistant' }}
      title={<Group gap="xs" wrap="nowrap">
        <Sparkles size={18} color="var(--mantine-primary-color-filled)" />
        <Text fw={650}>Assistant Terra</Text>
      </Group>}>
      <Stack gap="md">
        <Box component="form" onSubmit={event => { event.preventDefault(); void submit() }}>
          <Group align="flex-end" wrap="nowrap" gap="xs">
            <Textarea data-autofocus autosize minRows={2} maxRows={5} size="md"
              style={{ flex: 1 }} aria-label="Votre demande" maxLength={2400}
              placeholder="Que souhaitez-vous faire dans Kiro & Nina ?"
              value={request} onChange={event => setRequest(event.currentTarget.value)}
              onKeyDown={event => {
                if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                  event.preventDefault()
                  void submit()
                }
              }} />
            <ActionIcon type="submit" size={42} variant="filled" disabled={!request.trim() || running || busy === 'confirm'}
              loading={busy === 'submit'} aria-label="Envoyer la demande">
              <ArrowUp size={20} />
            </ActionIcon>
          </Group>
          <Group justify="space-between" mt={6} gap="xs">
            <Text size="xs" c="dimmed">Votre demande est envoyée à Terra.</Text>
            <Text size="xs" c="dimmed" visibleFrom="xs"><Kbd size="xs">Entrée</Kbd> pour envoyer</Text>
          </Group>
        </Box>

        {!run && !error && <Stack gap={4}>
          {['Comment créer un sujet personnalisé ?', 'Ouvre mes Corrections', 'Combien d’élèves ai-je par classe ?'].map(example =>
            <Button key={example} variant="subtle" color="gray" justify="space-between"
              rightSection={<ArrowRight size={14} />} onClick={() => setRequest(example)}>
              {example}
            </Button>)}
        </Stack>}

        {error && <Alert color="red" role="alert">{error}</Alert>}

        {run && <ScrollArea.Autosize mah="48dvh" offsetScrollbars>
          <Stack gap="sm" aria-live="polite">
            <Paper bg="var(--mp-surface-sunken)" p="sm" radius="md">
              <Text size="sm" fw={550} style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{run.request}</Text>
            </Paper>
            {running && <Group gap="xs" py="xs" wrap="nowrap">
              <Loader size={16} />
              <Text size="sm" c="dimmed">Terra travaille. Vous pouvez fermer cette fenêtre.</Text>
            </Group>}
            {run.message && <Text size="sm" style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{run.message}</Text>}
            {destinations.length > 0 && <Stack gap={4}>
              {destinations.map(link => <Anchor size="sm" component={Link} to={link.url} key={link.url}
                onClick={event => {
                  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
                  event.preventDefault()
                  go(link)
                }}>
                {link.label} <ArrowRight size={13} style={{ verticalAlign: 'middle' }} />
              </Anchor>)}
            </Stack>}
            {run.preview && <Alert color={run.preview.kind === 'remove' ? 'red' : 'indigo'} title="Action à confirmer">
              <Stack align="flex-start" gap="xs">
                <Text size="sm">{run.preview.label}</Text>
                <Button size="xs" color={run.preview.kind === 'remove' ? 'red' : 'indigo'}
                  loading={busy === 'confirm'} disabled={busy === 'submit'}
                  onClick={() => void confirm()}>
                  {run.preview.kind === 'remove' ? 'Confirmer la suppression' : 'Confirmer la modification'}
                </Button>
              </Stack>
            </Alert>}
            {run.result && <Alert color="teal" icon={<Check size={16} />} title="Modification enregistrée">
              <Text size="sm">{run.result.label}</Text>
              <Anchor size="sm" component={Link} to={`/eleves?class=${encodeURIComponent(run.result.class_id)}`}
                onClick={event => {
                  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
                  event.preventDefault()
                  if (run.result) go({ url: `/eleves?class=${encodeURIComponent(run.result.class_id)}`,
                    label: 'Voir la classe', cycle: run.result.cycle })
                }}>
                Voir la classe
              </Anchor>
            </Alert>}
            {run.error && <Alert color="red">
              <Text size="sm">{run.error}</Text>
              {run.status === 'failed' && <Button variant="subtle" size="compact-xs" mt={4}
                onClick={() => setRequest(run.request)}>Reprendre la demande</Button>}
            </Alert>}
          </Stack>
        </ScrollArea.Autosize>}
      </Stack>
    </Modal>
  </>
}
