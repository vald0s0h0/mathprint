// Écran Sujets : la liste des sujets, groupés par classe et filtrés par le
// cycle global, et UN assistant « Créer un sujet » (création automatique
// personnalisée par élève, ou composition manuelle — cf. SubjectWizard). La
// génération tourne dans un worker de fond côté API : l'assistant se ferme dès
// la mise en file, et la liste affiche la progression jusqu'à "prêt".
import {
  Alert, Badge, Button, Card, Group, Menu, Modal, Stack, Text, Title, Tooltip,
} from '@mantine/core'
import { notifications } from '@mantine/notifications'
import {
  AlertTriangle, Copy, CopyPlus, Eye, FileText, Plus, Printer, RotateCcw, ScrollText, Trash2,
} from 'lucide-react'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { api } from '../api'
import ActionsMenu from '../components/ActionsMenu'
import GenerationLogModal from '../components/GenerationLogModal'
import PdfPreviewModal from '../components/PdfPreview'
import PrintButton from '../components/PrintButton'
import type { WizardClass } from './subjects/SubjectWizard'
import { SubjectWizard, SujetWizard } from '../components/lazyModals'
import { useAppState } from '../state/AppState'
import { usePolling } from '../utils/usePolling'
import { count } from '../utils/plural'

type Cls = WizardClass & {
  school_id?: string | null; program_id?: string | null; series_id?: string | null
}
type Assessment = {
  id: string; title: string; type: string; status: string
  class_name: string; class_id: string; grade_level: string
  duplex: boolean
  personalization_mode: string; error_message: string | null
  // base de scoring du sujet ; un entraînement ne l'imprime pas
  note_base: number
  // sujet composé à la main (mode manuel) et nature de ses variantes :
  // '' | 'none' | 'anticheat' | 'level' ; ou personnalisé par élève (mode
  // automatique), avec ou sans problèmes
  manual: boolean; variant_kind: string; duplicate_version: number
  auto: boolean; problems: boolean
  overlay_distributed: boolean
  // une correction existe (même bloquée) : le sujet n'est plus supprimable
  has_correction: boolean
}

type SujetRow = {
  id: string; title: string; kind: string; status: string; created_at: string; message?: string | null
  passations: { id: string; class_name: string; status: string }[]
}
const SUJET_STATUS: Record<string, { label: string; color: string }> = {
  draft: { label: 'brouillon', color: 'gray' }, queued: { label: 'en file', color: 'yellow' },
  writing: { label: 'rédaction…', color: 'orange' }, paused: { label: 'en pause (quota)', color: 'orange' },
  ready: { label: 'à vérifier', color: 'blue' }, published: { label: 'publié', color: 'green' },
  failed: { label: 'échec', color: 'red' },
}

const VARIANT_LABEL: Record<string, string> = {
  anticheat: 'variantes aléatoires',
  level: 'variantes par niveau',
}

const STATUS_LABEL: Record<string, { label: string; color: string }> = {
  draft: { label: 'brouillon', color: 'gray' },
  queued: { label: 'en file', color: 'yellow' },
  generating: { label: 'génération…', color: 'orange' },
  ready: { label: 'prêt', color: 'blue' },
  error: { label: 'échec', color: 'red' },
  printed: { label: 'imprimé', color: 'cyan' },
  scanning: { label: 'scan en cours', color: 'orange' },
  finalized: { label: 'corrigé', color: 'green' },
}

export default function Subjects() {
  const [list, setList] = useState<Assessment[]>([])
  const [classes, setClasses] = useState<Cls[]>([])
  const [wizardOpen, setWizardOpen] = useState(false)
  const [previewId, setPreviewId] = useState<string | null>(null)
  const [logAssessment, setLogAssessment] = useState<Assessment | null>(null)
  const [duplicatingId, setDuplicatingId] = useState<string | null>(null)
  const [deleteTarget, setDeleteTarget] = useState<Assessment | null>(null)
  const [deleting, setDeleting] = useState(false)
  const { cycle, matches } = useAppState()
  const [params, setParams] = useSearchParams()

  // Nouvel assistant de création de sujets, derrière un interrupteur (décision 80)
  const [newWizard, setNewWizard] = useState(false)
  const [sujets, setSujets] = useState<SujetRow[]>([])
  const [resumeId, setResumeId] = useState<string | null>(null)
  useEffect(() => {
    api.get<{ enabled: boolean }>('/api/sujets/enabled').then((x) => setNewWizard(x.enabled)).catch(() => {})
  }, [])
  // Sujets et générations bougent toutes les secondes ; les classes, presque jamais :
  // elles sont relues à l'ouverture et après chaque action (refresh), pas en boucle.
  const refreshLive = useCallback(() => Promise.all([
    api.get<Assessment[]>('/api/assessments').then(setList).catch(() => {}),
    api.get<SujetRow[]>('/api/sujets').then(setSujets).catch(() => {}),
  ]), [])
  const refresh = useCallback(() => Promise.all([
    refreshLive(),
    api.get<Cls[]>('/api/classes').then(setClasses).catch(() => {}),
  ]), [refreshLive])
  useEffect(() => { void api.get<Cls[]>('/api/classes').then(setClasses).catch(() => {}) }, [])
  usePolling(refreshLive, 4000)

  // ouverture directe depuis le Dashboard (+ Créer un sujet)
  useEffect(() => {
    if (params.get('nouveau')) {
      setWizardOpen(true)
      params.delete('nouveau')
      setParams(params, { replace: true })
    }
  }, [params, setParams])

  const cycleClasses = useMemo(
    () => classes.filter((c) => matches(c.grade_level)), [classes, matches])

  const groups = useMemo(() => {
    const filtered = list.filter((a) => matches(a.grade_level))
    const by = new Map<string, { cls: string; grade: string; rows: Assessment[] }>()
    for (const a of filtered) {
      const key = a.class_id || a.class_name
      if (!by.has(key)) by.set(key, { cls: a.class_name, grade: a.grade_level, rows: [] })
      by.get(key)!.rows.push(a)
    }
    return [...by.values()].sort((x, y) => x.cls.localeCompare(y.cls))
  }, [list, matches])

  async function retry(a: Assessment) {
    try {
      await api.post(`/api/assessments/${a.id}/generate`, { font_size: 10 })
      notifications.show({ color: 'blue', message: 'Nouvel essai en file de génération' })
      refresh()
    } catch (e) {
      notifications.show({ color: 'red', message: (e as Error).message })
    }
  }

  // Classes pouvant recevoir le sujet : même cycle, même établissement et même
  // référentiel (le backend refuse les autres).
  function otherClasses(a: Assessment) {
    const origin = classes.find((c) => c.id === a.class_id)
    if (!origin) return []
    return classes.filter((c) => c.id !== origin.id && c.grade_level === origin.grade_level
      && c.school_id === origin.school_id && c.program_id === origin.program_id
      && c.series_id === origin.series_id)
  }

  async function duplicate(a: Assessment, classId?: string) {
    setDuplicatingId(a.id)
    try {
      const created = await api.post<{ title: string }>(`/api/assessments/${a.id}/duplicate`,
        classId ? { class_id: classId } : undefined)
      notifications.show({
        color: 'blue',
        message: `« ${created.title} » est en file de génération`,
      })
      refresh()
    } catch (e) {
      notifications.show({ color: 'red', message: (e as Error).message })
    } finally {
      setDuplicatingId(null)
    }
  }

  async function markPrinted(a: Assessment) {
    try {
      await api.post(`/api/assessments/${a.id}/mark-printed`)
      refresh()
    } catch (e) {
      notifications.show({ color: 'red', message: (e as Error).message })
    }
  }

  async function deleteSubject() {
    if (!deleteTarget) return
    setDeleting(true)
    try {
      await api.del(`/api/assessments/${deleteTarget.id}`)
      setDeleteTarget(null)
      refresh()
    } catch (e) {
      notifications.show({ color: 'red', message: (e as Error).message })
    } finally {
      setDeleting(false)
    }
  }

  return (
    <Stack gap="lg">
      <Group justify="space-between">
        <div>
          <Title order={2}>Sujets</Title>
          <Text size="sm" c="dimmed">
            {cycle === 'all' ? 'Tous les cycles' : `Cycle ${cycle}`} — groupés par classe
          </Text>
        </div>
        <Button leftSection={<Plus size={18} />} onClick={() => setWizardOpen(true)}>
          Créer un sujet
        </Button>
      </Group>

      {newWizard && sujets.some((x) => x.status !== 'published') && (
        <Card withBorder padding="sm">
          <Text fw={600} size="sm" mb={6}>Sujets en préparation</Text>
          <Stack gap={4}>
            {sujets.filter((x) => x.status !== 'published').slice(0, 8).map((x) => (
              <Group key={x.id} justify="space-between" wrap="nowrap">
                <Group gap={8} wrap="nowrap" style={{ minWidth: 0 }}>
                  <Badge size="sm" variant="dot" color={SUJET_STATUS[x.status]?.color ?? 'gray'}>{SUJET_STATUS[x.status]?.label ?? x.status}</Badge>
                  <Text size="sm" truncate>{x.title}</Text>
                  {x.message && <Text size="xs" c="dimmed" truncate>{x.message}</Text>}
                </Group>
                <Group gap={4} wrap="nowrap">
                  <Button size="xs" variant="light" onClick={() => { setResumeId(x.id); setWizardOpen(true) }}>
                    {x.status === 'ready' ? 'Vérifier et valider' : x.status === 'draft' ? 'Reprendre' : 'Suivre'}</Button>
                  {['draft', 'ready', 'failed', 'paused'].includes(x.status) && (
                    <Button size="xs" variant="subtle" color="red" onClick={async () => {
                      try { await api.del(`/api/sujets/${x.id}`); refresh() } catch (e) { notifications.show({ color: 'red', message: (e as Error).message }) }
                    }}><Trash2 size={14} /></Button>)}
                </Group>
              </Group>
            ))}
          </Stack>
        </Card>
      )}

      {groups.length === 0 && (
        <Card withBorder padding="xl">
          <Stack align="center" gap="xs">
            <FileText size={36} strokeWidth={1.4} opacity={0.5} />
            <Text fw={600}>Aucun sujet {cycle !== 'all' && `en ${cycle}`}</Text>
            <Text size="sm" c="dimmed" ta="center" maw={520}>
              Choisissez vos exercices vous-même, ou laissez la plateforme préparer une
              copie personnalisée pour chaque élève dès que la classe a un sujet corrigé.
            </Text>
            <Button mt="xs" leftSection={<Plus size={16} />} onClick={() => setWizardOpen(true)}>
              Créer un sujet
            </Button>
          </Stack>
        </Card>
      )}

      {groups.map((g) => (
        <div key={g.cls}>
          <Group gap={8} mb="xs">
            <Text fw={700}>{g.cls}</Text>
            <Badge size="sm" variant="light">{g.grade}</Badge>
            <Text size="xs" c="dimmed">{count(g.rows.length, 'sujet(s)')}</Text>
          </Group>
          <Stack gap="xs">
            {g.rows.map((a) => {
              const done = a.overlay_distributed
              const st = done ? { label: 'terminé', color: 'gray' }
                : STATUS_LABEL[a.status] ?? { label: a.status, color: 'gray' }
              return (
                <Card key={a.id} withBorder padding="sm" style={done ? {
                  opacity: 0.55, background: 'var(--mp-surface-muted)',
                } : undefined}>
                  <Group justify="space-between" wrap="nowrap">
                    <Group gap="sm" wrap="nowrap" style={{ minWidth: 0 }}>
                      <Badge variant="light" color={a.type === 'control' ? 'red' : 'blue'} w={104}>
                        {a.type === 'control' ? 'Contrôle' : 'Entraînement'}
                      </Badge>
                      <Tooltip label={`${a.type === 'control' ? 'Noté' : 'Scoré'} sur ${a.note_base} points`}>
                        <Badge size="sm" variant="outline"
                          color={a.type === 'control' ? 'red' : 'gray'}>/{a.note_base}</Badge>
                      </Tooltip>
                      <Text fw={600} lineClamp={1}>{a.title}</Text>
                      {a.duplicate_version > 1 && (
                        <Badge size="sm" variant="filled" color="indigo">
                          v{a.duplicate_version}
                        </Badge>
                      )}
                      <Badge size="sm" variant="dot" color={st.color}>{st.label}</Badge>
                      {a.manual && (
                        <Tooltip label={VARIANT_LABEL[a.variant_kind]
                          ? `Composé à la main — ${VARIANT_LABEL[a.variant_kind]}`
                          : 'Composé à la main'}>
                          <Badge size="sm" variant="light" color="grape">sur mesure</Badge>
                        </Tooltip>
                      )}
                      {a.auto && (
                        <Tooltip label={a.problems
                          ? 'Une copie personnalisée par élève, avec problèmes pour les plus forts'
                          : 'Une copie personnalisée par élève'}>
                          <Badge size="sm" variant="light" color="violet">personnalisé</Badge>
                        </Tooltip>
                      )}
                    </Group>
                    <Group gap="xs" wrap="nowrap">
                      {['queued', 'generating', 'error'].includes(a.status) && (
                        <Button size="xs" variant="light" color="gray"
                          leftSection={<ScrollText size={14} />}
                          onClick={() => setLogAssessment(a)}>
                          Voir log
                        </Button>
                      )}
                      {a.status === 'error' && (
                        <Button size="xs" color="red" variant="light"
                          leftSection={<RotateCcw size={14} />} onClick={() => retry(a)}>
                          Réessayer
                        </Button>
                      )}
                      {['ready', 'printed', 'scanning', 'finalized'].includes(a.status) && (
                        <>
                          <Button size="xs" variant="subtle" leftSection={<Eye size={14} />}
                            onClick={() => setPreviewId(a.id)}>
                            Aperçu
                          </Button>
                          {a.status !== 'finalized' && (
                            <PrintButton assessmentId={a.id} file="subject_batch.pdf"
                              label="Imprimer les sujets" assessmentDuplex={a.duplex} />
                          )}
                          {a.status === 'finalized' && (
                            <PrintButton assessmentId={a.id} file="correction_overlay.pdf"
                              label="Imprimer l’overlay" />
                          )}
                        </>
                      )}
                      {!['queued', 'generating'].includes(a.status) && (
                        <ActionsMenu>
                          {a.manual && ['ready', 'printed', 'scanning', 'finalized'].includes(a.status) && (
                            <>
                              <Tooltip position="left" label="Recréer le même sujet avec la même variante pour chaque élève">
                                <Menu.Item leftSection={<Copy size={14} />}
                                  disabled={duplicatingId !== null}
                                  onClick={() => duplicate(a)}>
                                  Dupliquer même classe
                                </Menu.Item>
                              </Tooltip>
                              {otherClasses(a).map((c) => (
                                <Menu.Item key={c.id} leftSection={<CopyPlus size={14} />}
                                  disabled={duplicatingId !== null || !c.student_count}
                                  onClick={() => duplicate(a, c.id)}>
                                  Dupliquer vers {c.name}{c.student_count ? '' : ' (aucun élève)'}
                                </Menu.Item>
                              ))}
                            </>
                          )}
                          {a.status === 'ready' && (
                            <Menu.Item leftSection={<Printer size={14} />} onClick={() => markPrinted(a)}>
                              Marquer comme imprimé
                            </Menu.Item>
                          )}
                          <Menu.Item color="red" leftSection={<Trash2 size={14} />}
                            disabled={a.has_correction} onClick={() => setDeleteTarget(a)}>
                            {a.has_correction ? 'Supprimer (correction déjà faite)' : 'Supprimer'}
                          </Menu.Item>
                        </ActionsMenu>
                      )}
                    </Group>
                  </Group>
                  {a.status === 'error' && a.error_message && (
                    <Alert mt="xs" color="red" p="xs" icon={<AlertTriangle size={14} />}>
                      {a.error_message}
                    </Alert>
                  )}
                </Card>
              )
            })}
          </Stack>
        </div>
      ))}

      <PdfPreviewModal assessmentId={previewId} opened={!!previewId}
        onClose={() => setPreviewId(null)} />

      <Modal opened={!!deleteTarget} onClose={() => setDeleteTarget(null)}
        title={<Text fw={650}>Supprimer le sujet</Text>}>
        <Stack>
          <Text size="sm">
            Supprimer définitivement « {deleteTarget?.title} » ({deleteTarget?.class_name}) ?
          </Text>
          <Text size="xs" c="dimmed">
            Le sujet, ses copies et ses PDF disparaissent. Des copies déjà imprimées ne
            pourront plus être corrigées : leur code de page ne renverra plus vers aucun sujet.
          </Text>
          <Group justify="flex-end">
            <Button variant="subtle" onClick={() => setDeleteTarget(null)}>Annuler</Button>
            <Button color="red" loading={deleting} onClick={deleteSubject}>Supprimer</Button>
          </Group>
        </Stack>
      </Modal>

      <GenerationLogModal assessmentId={logAssessment?.id ?? null}
        title={logAssessment?.title} onClose={() => setLogAssessment(null)} />

      {newWizard ? (
        <SujetWizard opened={wizardOpen} classes={cycleClasses} resumeId={resumeId}
          onClose={() => { setWizardOpen(false); setResumeId(null) }} onCreated={refresh} />
      ) : (
        <SubjectWizard opened={wizardOpen} classes={cycleClasses}
          onClose={() => setWizardOpen(false)} onCreated={refresh} />
      )}
    </Stack>
  )
}
