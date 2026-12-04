// Écran Élèves (§9.4) : classes du cycle filtré, assistant de création de
// classe (nom, cycle, année, élèves collés), tableau enrichi qui se compacte
// quand le volet de détail s'ouvre à droite.
import {
  ActionIcon, Badge, Button, Card, Checkbox, Grid, Group, Progress, ScrollArea,
  Select, Stack, Table, Tabs, Text, TextInput, Title, Tooltip,
} from '@mantine/core'
import { notifications } from '@mantine/notifications'
import { AlertTriangle, GripVertical, Lock, Plus, RefreshCw, Users, X } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { api } from '../api'
import { useLocation, useSearchParams } from 'react-router-dom'
import ClassEditor, { type ClassRow } from '../components/ClassEditor'
import StudentRosterModal from '../components/StudentRosterModal'
import CompactClassSelector, { sortClassChoices } from '../components/CompactClassSelector'
import { CYCLES, useAppState, type Cycle } from '../state/AppState'
import { masteryColor } from '../utils/mastery'
import { mathPlain } from '../utils/mathPlain'
import MathText, { MathAnswer } from '../components/MathText'
import {
  ClassFamilyReportsModal, ClassReadinessModal, StudentFamilyReport, StudentReadinessPanel,
} from '../components/StudentFollowup'
import { count } from '../utils/plural'

type Cls = ClassRow
type StudentRow = {
  id: string; name: string; order_index: number; dyslexic: boolean; pseudonym: string
  level: number | null; level_locked: boolean
  avg_mastery: number | null; due_count: number; evidence_count: number
}
type Detail = {
  id: string; name: string; order_index: number; dyslexic: boolean; pseudonym: string
  class_name: string | null; level: number | null; level_locked: boolean
  evidence_count: number
  competencies: { code: string; short_id: string; label: string; domain: string; chapter: string; mastery: number; confidence: number; recall_probability: number; strength: number; priority: number; due_at: string }[]
  due: { code: string; short_id: string; label: string; chapter: string; reason: string; recall_probability: number; priority: number; days_since: number | null }[]
}
// Une ligne d'historique = un exercice fait, tel que le moteur de sujets le lit
type HistoryRow = {
  id: string; occurred_at: string; assessment_title: string; assessment_type: string
  competency_short_id: string; competency_label: string; chapter: string
  difficulty_level: number; response_type: string; answer_text: string
  success_ratio: number; points_earned: number; bareme_points: number
}
const LEVEL_LABELS: Record<number, { label: string; color: string }> = {
  1: { label: 'Facile', color: 'teal' },
  2: { label: 'Base', color: 'blue' },
  3: { label: 'Difficile', color: 'grape' },
}
type Report = { id: string; period: string; content: string; status: string }
type Year = { id: string; label: string; active: boolean }

// ligne compacte : ID court + chapitre + libellé (un libellé isolé comme
// "Automatismes" ne dit rien sans son chapitre) + mini-barre + % rappel
function CompetencyRow({ c }: { c: Detail['competencies'][0] }) {
  const full = c.chapter ? `${c.chapter} · ${c.label}` : c.label
  return (
    <Group gap={8} wrap="nowrap" py={2} title={mathPlain(full)}>
      <Text size="xs" style={{ flex: 1, minWidth: 0 }} lineClamp={1}>
        {c.short_id && <Text span c="dimmed" mr={4}>{c.short_id}</Text>}
        <MathText text={full} />
      </Text>
      {/* la barre pleine = maîtrise acquise, la portion foncée = ce qu'il en
          reste aujourd'hui (maîtrise x fraîcheur) : c'est l'écart entre les deux
          qui dit l'oubli */}
      <Tooltip label={`Maîtrise ${(c.mastery * 100).toFixed(0)} % · encore fraîche ${(c.strength * 100).toFixed(0)} %`}>
        <Progress.Root size={6} w={70} style={{ flexShrink: 0 }}>
          <Progress.Section value={c.strength * 100} color={masteryColor(c.mastery)} />
          <Progress.Section value={Math.max(0, (c.mastery - c.strength) * 100)}
            color={masteryColor(c.mastery)} opacity={0.28} />
        </Progress.Root>
      </Tooltip>
      <Text size="xs" c="dimmed" w={34} ta="right" style={{ flexShrink: 0 }}>
        {(c.mastery * 100).toFixed(0)} %
      </Text>
      <Tooltip label="Priorité de travail — c’est ce score qui choisit les exercices d’un sujet individuel">
        <Badge size="xs" variant="light" w={64} style={{ flexShrink: 0 }}
          color={c.priority > 0.5 ? 'orange' : 'gray'}>
          P {(c.priority * 100).toFixed(0)} %
        </Badge>
      </Tooltip>
    </Group>
  )
}

export default function Students() {
  const [classes, setClasses] = useState<Cls[]>([])
  const [years, setYears] = useState<Year[]>([])
  const [selClass, setSelClass] = useState<Cls | null>(null)
  const [students, setStudents] = useState<StudentRow[]>([])
  const [detail, setDetail] = useState<Detail | null>(null)
  const [history, setHistory] = useState<HistoryRow[]>([])
  const [reports, setReports] = useState<Report[]>([])
  const [rosterOpen, setRosterOpen] = useState(false)
  const [draggedId, setDraggedId] = useState<string | null>(null)
  const { cycle, matches, subject, setCycle } = useAppState()

  const [wizardOpen, setWizardOpen] = useState(false)
  const [readinessOpen, setReadinessOpen] = useState(false)
  const [familyOpen, setFamilyOpen] = useState(false)
  const [editingClass, setEditingClass] = useState<ClassRow | null>(null)
  const [params] = useSearchParams()
  const { key: locationKey } = useLocation()
  const followedClassLink = useRef<string | null>(null)
  const requestedClass = params.get('class')
  function openWizard() { setEditingClass(null); setWizardOpen(true) }
  function refreshClasses() { api.get<Cls[]>('/api/classes').then(setClasses) }
  useEffect(refreshClasses, [])
  useEffect(() => { if (selClass) void pickClass(selClass) }, [subject])

  useEffect(() => {
    function onRosterChanged(event: Event) {
      refreshClasses()
      if ((event as CustomEvent<string>).detail === selClass?.id && selClass) void pickClass(selClass)
    }
    window.addEventListener('mathprint:roster-changed', onRosterChanged)
    return () => window.removeEventListener('mathprint:roster-changed', onRosterChanged)
  }, [selClass, subject])

  const cycleClasses = useMemo(
    () => sortClassChoices(classes.filter((c) => matches(c.grade_level))), [classes, matches])

  // Première classe sélectionnée automatiquement, et repli sur la première du
  // nouveau cycle lorsque le filtre global change.
  useEffect(() => {
    if (requestedClass && followedClassLink.current !== locationKey) {
      const target = classes.find(c => c.id === requestedClass)
      if (target) {
        // classe hors du filtre : on passe à son cycle (l'effet repasse alors) ; si le
        // filtre ne peut pas y passer, le lien est abandonné pour la classe par défaut,
        // sans quoi la page resterait vide
        if (!matches(target.grade_level)) {
          if (CYCLES.includes(target.grade_level as Cycle) && setCycle(target.grade_level as Cycle)) return
          followedClassLink.current = locationKey
        } else {
          followedClassLink.current = locationKey
          if (selClass?.id !== target.id) void pickClass(target)
          return
        }
      }
    }
    if (cycleClasses.length === 0) {
      setSelClass(null); setStudents([]); setDetail(null)
    } else if (!selClass || !cycleClasses.some((schoolClass) => schoolClass.id === selClass.id)) {
      void pickClass(cycleClasses[0])
    }
  }, [classes, cycleClasses, locationKey, matches, requestedClass, selClass, setCycle])

  async function pickClass(c: Cls) {
    setSelClass(c); setDetail(null)
    setStudents(await api.get<StudentRow[]>(`/api/classes/${c.id}/students?subject_id=${subject}`))
  }

  async function pickStudent(id: string) {
    setHistory([])
    setDetail(await api.get<Detail>(`/api/students/${id}?subject_id=${subject}`))
    setReports(await api.get<Report[]>(`/api/students/${id}/reports?subject_id=${subject}`))
    const h = await api.get<{ items: HistoryRow[] }>(`/api/students/${id}/history?subject_id=${subject}`)
    setHistory(h.items)
  }


  async function moveStudent(targetId: string) {
    if (!selClass || !draggedId || draggedId === targetId) return
    const from = students.findIndex((s) => s.id === draggedId)
    const to = students.findIndex((s) => s.id === targetId)
    if (from < 0 || to < 0) return
    const previous = students
    const reordered = [...students]
    const [moved] = reordered.splice(from, 1)
    reordered.splice(to, 0, moved)
    setStudents(reordered.map((s, index) => ({ ...s, order_index: index })))
    setDraggedId(null)
    try {
      await api.put(`/api/classes/${selClass.id}/students/order`, {
        student_ids: reordered.map((s) => s.id),
      })
    } catch (e) {
      setStudents(previous)
      notifications.show({ color: 'red', message: (e as Error).message })
    }
  }

  async function setDyslexic(student: StudentRow, dyslexic: boolean) {
    const previous = students
    setStudents(students.map((s) => s.id === student.id ? { ...s, dyslexic } : s))
    if (detail?.id === student.id) setDetail({ ...detail, dyslexic })
    try {
      await api.patch(`/api/students/${student.id}`, { dyslexic })
    } catch (e) {
      setStudents(previous)
      notifications.show({ color: 'red', message: (e as Error).message })
    }
  }

  async function recomputeLevel() {
    if (!detail) return
    try {
      const r = await api.post<{ level: number; reason: string }>(
        `/api/students/${detail.id}/level/recompute?subject_id=${subject}`)
      notifications.show({ color: 'blue', message: `Niveau ${r.level} — ${r.reason}` })
      pickStudent(detail.id)
    } catch (e) {
      notifications.show({ color: 'red', message: (e as Error).message })
    }
  }

  async function makeReport() {
    if (!detail) return
    await api.post(`/api/students/${detail.id}/reports?period=période courante&subject_id=${subject}`)
    setReports(await api.get<Report[]>(`/api/students/${detail.id}/reports?subject_id=${subject}`))
  }

  const compact = !!detail // le tableau se simplifie quand le volet est ouvert

  return (
    <Stack gap="lg">
      <Group justify="space-between">
        <div>
          <Title order={2}>Élèves</Title>
          <Text size="sm" c="dimmed">
            {cycle === 'all' ? 'Tous les cycles' : `Cycle ${cycle}`} — le niveau 1-10
            est privé professeur, jamais imprimé sur les copies.
          </Text>
        </div>
        <Button leftSection={<Plus size={16} />} onClick={openWizard}>
          Nouvelle classe
        </Button>
      </Group>

      <Grid gutter="lg">
        <Grid.Col span={1.5}>
          <CompactClassSelector classes={cycleClasses} value={selClass?.id ?? null}
            onChange={(schoolClass) => void pickClass(schoolClass as Cls)} />
        </Grid.Col>

        <Grid.Col span={compact ? 4 : 10.5}>
          {selClass ? (
            <Stack gap="xs">
              <Group justify="space-between">
                <Group><Title order={4}>{selClass.name}</Title><Button size="compact-xs" variant="subtle" onClick={() => { setEditingClass(selClass); setWizardOpen(true) }}>Modifier la classe</Button></Group>
                <Group gap="xs">
                  <Button size="xs" variant="subtle" onClick={() => setReadinessOpen(true)}>
                    Prêt pour l’examen
                  </Button>
                  <Button size="xs" variant="subtle" onClick={() => setFamilyOpen(true)}>
                    Bilans famille
                  </Button>
                  <Button size="xs" variant="light" leftSection={<Users size={14} />}
                    onClick={() => setRosterOpen(true)}>
                    Gestion des élèves
                  </Button>
                </Group>
              </Group>
              <Table highlightOnHover verticalSpacing={6}>
                <Table.Thead>
                  <Table.Tr>
                    <Table.Th w={58}>Ordre</Table.Th>
                    <Table.Th>Élève</Table.Th>
                    <Table.Th w={72}>Dys.</Table.Th>
                    <Table.Th w={80}>Niveau</Table.Th>
                    {!compact && <Table.Th w={160}>Maîtrise moyenne</Table.Th>}
                    {!compact && <Table.Th w={90}>À revoir</Table.Th>}
                    {!compact && <Table.Th w={80}>Preuves</Table.Th>}
                  </Table.Tr>
                </Table.Thead>
                <Table.Tbody>
                  {students.map((s, index) => (
                    <Table.Tr key={s.id} draggable
                      style={{ cursor: 'pointer', opacity: draggedId === s.id ? 0.5 : 1 }}
                      bg={detail?.id === s.id ? 'var(--mantine-primary-color-light)' : undefined}
                      onDragStart={(e) => {
                        setDraggedId(s.id)
                        e.dataTransfer.effectAllowed = 'move'
                      }}
                      onDragEnd={() => setDraggedId(null)}
                      onDragOver={(e) => { e.preventDefault(); e.dataTransfer.dropEffect = 'move' }}
                      onDrop={(e) => { e.preventDefault(); void moveStudent(s.id) }}
                      onClick={() => pickStudent(s.id)}>
                      <Table.Td>
                        <Group gap={4} wrap="nowrap">
                          <GripVertical size={15} color="var(--mantine-color-gray-5)" />
                          <Text size="xs" c="dimmed">{index + 1}</Text>
                        </Group>
                      </Table.Td>
                      <Table.Td>
                        <Text size="sm" fw={detail?.id === s.id ? 650 : 450}>
                          {s.name}
                        </Text>
                      </Table.Td>
                      <Table.Td onClick={(e) => e.stopPropagation()}>
                        <Tooltip label="Imprimer les sujets de cet élève en OpenDyslexic">
                          <Checkbox checked={s.dyslexic}
                            aria-label={`Police OpenDyslexic pour ${s.name}`}
                            onChange={(e) => void setDyslexic(s, e.currentTarget.checked)} />
                        </Tooltip>
                      </Table.Td>
                      <Table.Td>
                        {s.level != null ? (
                          <Badge size="sm" variant="light" color="grape"
                            rightSection={s.level_locked ? <Lock size={10} /> : undefined}>
                            {s.level}/10
                          </Badge>
                        ) : <Text size="xs" c="dimmed">—</Text>}
                      </Table.Td>
                      {!compact && (
                        <Table.Td>
                          {s.avg_mastery != null ? (
                            <Group gap={6} wrap="nowrap">
                              <Progress value={s.avg_mastery * 100} size="sm" w={90}
                                color={masteryColor(s.avg_mastery)} />
                              <Text size="xs" c="dimmed">{(s.avg_mastery * 100).toFixed(0)} %</Text>
                            </Group>
                          ) : <Text size="xs" c="dimmed">aucune donnée</Text>}
                        </Table.Td>
                      )}
                      {!compact && (
                        <Table.Td>
                          {s.due_count > 0
                            ? <Badge size="sm" color="orange" variant="light"
                                leftSection={<AlertTriangle size={10} />}>{s.due_count}</Badge>
                            : <Text size="xs" c="dimmed">0</Text>}
                        </Table.Td>
                      )}
                      {!compact && (
                        <Table.Td><Text size="xs" c="dimmed">{s.evidence_count}</Text></Table.Td>
                      )}
                    </Table.Tr>
                  ))}
                </Table.Tbody>
              </Table>
              {students.length === 0 && (
                <Text size="sm" c="dimmed" ta="center" py="md">
                  Aucun élève — utilisez « Gestion des élèves » pour coller la liste.
                </Text>
              )}
            </Stack>
          ) : (
            <Card withBorder padding="xl">
              <Text size="sm" c="dimmed" ta="center">
                Sélectionnez une classe à gauche pour voir ses élèves.
              </Text>
            </Card>
          )}
        </Grid.Col>

        {detail && (
          <Grid.Col span={6.5}>
            <Card withBorder padding="lg">
              <Group justify="space-between" align="flex-start">
                <div>
                  <Title order={4}>{detail.name}</Title>
                  <Text size="xs" c="dimmed">
                    {detail.class_name} · {count(detail.evidence_count, 'preuve(s)')} de compétence
                  </Text>
                </div>
                <Group gap="xs">
                  {detail.level != null && (
                    <Tooltip label="Niveau pédagogique 1-10 — privé professeur">
                      <Badge color="grape" variant="light"
                        rightSection={detail.level_locked ? <Lock size={10} /> : undefined}>
                        Niveau {detail.level}/10
                      </Badge>
                    </Tooltip>
                  )}
                  <ActionIcon variant="subtle" color="gray" onClick={() => setDetail(null)}
                    aria-label="Fermer le volet">
                    <X size={16} />
                  </ActionIcon>
                </Group>
              </Group>
              <Tabs defaultValue="comp" mt="md">
                <Tabs.List>
                  <Tabs.Tab value="comp">Compétences</Tabs.Tab>
                  <Tabs.Tab value="oubli">
                    Oubli {detail.due.length > 0 && `(${detail.due.length})`}
                  </Tabs.Tab>
                  <Tabs.Tab value="historique">
                    Historique {history.length > 0 && `(${history.length})`}
                  </Tabs.Tab>
                  <Tabs.Tab value="examen">Examen</Tabs.Tab>
                  <Tabs.Tab value="famille">Bilan famille</Tabs.Tab>
                  <Tabs.Tab value="rapports">Comptes rendus</Tabs.Tab>
                </Tabs.List>
                <Tabs.Panel value="comp" pt="sm">
                  <ScrollArea.Autosize mah="calc(100vh - 340px)">
                    <Stack gap="xs">
                      {detail.competencies.length === 0 &&
                        <Text c="dimmed" size="sm">Aucune preuve finalisée pour l’instant.</Text>}
                      {Object.entries(
                        detail.competencies.reduce<Record<string, Detail['competencies']>>((acc, c) => {
                          (acc[c.domain || 'Autres'] ??= []).push(c)
                          return acc
                        }, {}),
                      ).map(([domain, comps]) => (
                        <div key={domain}>
                          <Text size="xs" fw={700} c="dimmed" tt="uppercase" mb={2}>
                            {domain} ({comps.length})
                          </Text>
                          {comps.sort((a, b) => a.chapter.localeCompare(b.chapter) || a.label.localeCompare(b.label))
                            .map((c) => <CompetencyRow key={c.code} c={c} />)}
                        </div>
                      ))}
                    </Stack>
                  </ScrollArea.Autosize>
                  <Button size="xs" variant="light" mt="sm"
                    leftSection={<RefreshCw size={13} />} onClick={recomputeLevel}>
                    Recalculer le niveau
                  </Button>
                </Tabs.Panel>
                <Tabs.Panel value="oubli" pt="sm">
                  {/* Trié par PRIORITÉ, pas par un verdict « due / pas due » :
                      c'est ce classement-là qui décide de ce qui revient sur le
                      prochain sujet individuel. */}
                  {detail.due.length === 0
                    ? <Text c="dimmed" size="sm">Aucune compétence à réviser.</Text>
                    : detail.due.map((d, i) => {
                      const full = d.chapter ? `${d.chapter} · ${d.label}` : d.label
                      return (
                        <Group key={i} justify="space-between" mt="xs" wrap="nowrap">
                          <Text size="sm" lineClamp={1} title={mathPlain(full)}>
                            {d.short_id && <Text span c="dimmed" mr={4}>{d.short_id}</Text>}
                            <MathText text={full} />
                          </Text>
                          <Group gap={6} wrap="nowrap" style={{ flexShrink: 0 }}>
                            {d.days_since != null && (
                              <Tooltip label="Jours depuis le dernier devoir portant cette compétence">
                                <Text size="xs" c="dimmed">{Math.round(d.days_since)} j</Text>
                              </Tooltip>
                            )}
                            <Badge color="orange" variant="light">{d.reason}</Badge>
                            <Tooltip label="Priorité de travail">
                              <Badge color={d.priority > 0.7 ? 'red' : 'orange'} variant="filled">
                                {(d.priority * 100).toFixed(0)} %
                              </Badge>
                            </Tooltip>
                          </Group>
                        </Group>
                      )
                    })}
                </Tabs.Panel>
                <Tabs.Panel value="historique" pt="sm">
                  {/* Le suivi rendu vérifiable : chaque exercice fait, avec sa
                      date, son dérivé, la réponse de l'élève et sa réussite.
                      C'est exactement ce que lit le moteur de sujets
                      individuels — si une ligne manque ici, elle lui manque. */}
                  {history.length === 0 ? (
                    <Text c="dimmed" size="sm">
                      Aucun exercice corrigé pour l’instant. L’historique se remplit
                      à la validation de chaque correction.
                    </Text>
                  ) : (
                    <ScrollArea.Autosize mah="calc(100vh - 340px)">
                      <Table striped highlightOnHover verticalSpacing={4}>
                        <Table.Thead>
                          <Table.Tr>
                            <Table.Th>Date</Table.Th>
                            <Table.Th>Compétence</Table.Th>
                            <Table.Th>Dérivé</Table.Th>
                            <Table.Th>Réponse</Table.Th>
                            <Table.Th ta="right">Résultat</Table.Th>
                          </Table.Tr>
                        </Table.Thead>
                        <Table.Tbody>
                          {history.map((h) => {
                            const lvl = LEVEL_LABELS[h.difficulty_level] ?? LEVEL_LABELS[2]
                            const juste = h.success_ratio >= 0.999
                            const partiel = !juste && h.success_ratio > 0
                            const full = h.chapter
                              ? `${h.chapter} · ${h.competency_label}` : h.competency_label
                            return (
                              <Table.Tr key={h.id}>
                                <Table.Td>
                                  <Text size="xs" style={{ whiteSpace: 'nowrap' }}>
                                    {h.occurred_at.slice(0, 10).split('-').reverse().join('/')}
                                  </Text>
                                  <Text size="xs" c="dimmed" lineClamp={1}
                                    title={h.assessment_title}>
                                    {h.assessment_title}
                                  </Text>
                                </Table.Td>
                                <Table.Td>
                                  <Text size="xs" lineClamp={1} title={mathPlain(full)}>
                                    {h.competency_short_id && (
                                      <Text span c="dimmed" mr={4}>{h.competency_short_id}</Text>
                                    )}
                                    <MathText text={h.competency_label} />
                                  </Text>
                                </Table.Td>
                                <Table.Td>
                                  <Badge size="xs" variant="light" color={lvl.color}>
                                    {lvl.label}
                                  </Badge>
                                </Table.Td>
                                <Table.Td>
                                  <Text size="xs" c={h.answer_text ? undefined : 'dimmed'}
                                    lineClamp={1} title={mathPlain(h.answer_text)}>
                                    <MathAnswer text={h.answer_text} fallback="(sans réponse)" />
                                  </Text>
                                </Table.Td>
                                <Table.Td ta="right">
                                  <Badge size="xs" variant="light"
                                    color={juste ? 'teal' : partiel ? 'yellow' : 'red'}>
                                    {juste ? 'Juste' : partiel
                                      ? `${(h.success_ratio * 100).toFixed(0)} %` : 'Faux'}
                                  </Badge>
                                </Table.Td>
                              </Table.Tr>
                            )
                          })}
                        </Table.Tbody>
                      </Table>
                    </ScrollArea.Autosize>
                  )}
                </Tabs.Panel>
                <Tabs.Panel value="examen" pt="sm">
                  <StudentReadinessPanel studentId={detail.id} subject={subject} />
                </Tabs.Panel>
                <Tabs.Panel value="famille" pt="sm">
                  <StudentFamilyReport studentId={detail.id} subject={subject} />
                </Tabs.Panel>
                <Tabs.Panel value="rapports" pt="sm">
                  <Button size="xs" onClick={makeReport} mb="sm">Générer un compte rendu</Button>
                  {reports.map((r) => (
                    <Card key={r.id} withBorder mt="xs" padding="sm">
                      <Group justify="space-between">
                        <Badge size="xs" variant="light">{r.period}</Badge>
                        <Badge size="xs" variant="light"
                          color={r.status === 'approved' ? 'green' : 'gray'}>
                          {r.status === 'approved' ? 'approuvé' : r.status === 'draft' ? 'brouillon' : r.status}
                        </Badge>
                      </Group>
                      <Text size="sm" mt="xs"><MathText text={r.content} /></Text>
                      {r.status === 'draft' && (
                        <Button size="compact-xs" variant="light" mt="xs"
                          onClick={async () => {
                            await api.patch(`/api/students/reports/${r.id}`, { status: 'approved' })
                            pickStudent(detail.id)
                          }}>
                          Approuver
                        </Button>
                      )}
                    </Card>
                  ))}
                </Tabs.Panel>
              </Tabs>
            </Card>
          </Grid.Col>
        )}
      </Grid>

      <ClassReadinessModal classId={selClass?.id ?? null} subject={subject} opened={readinessOpen}
        onClose={() => setReadinessOpen(false)} />
      <ClassFamilyReportsModal classId={selClass?.id ?? null} subject={subject} opened={familyOpen}
        onClose={() => setFamilyOpen(false)} />
      <ClassEditor opened={wizardOpen} onClose={() => setWizardOpen(false)} onSaved={refreshClasses} editing={editingClass} />

      <StudentRosterModal classId={selClass?.id ?? null} className={selClass?.name}
        opened={rosterOpen} onClose={() => setRosterOpen(false)}
        onChanged={() => {
          if (!selClass) return
          void pickClass(selClass); refreshClasses()
        }} />
    </Stack>
  )
}
