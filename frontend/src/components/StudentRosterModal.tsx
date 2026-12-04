// Gestion des élèves d'une classe : arrivées et départs datés en cours d'année.
// Un départ n'efface rien (copies, notes, suivi conservés) ; seule une saisie
// erronée, sans aucune copie, peut être supprimée.
import {
  ActionIcon, Badge, Button, Divider, Group, Modal, ScrollArea, Stack, Table, Text, Textarea,
  TextInput, Tooltip,
} from '@mantine/core'
import { notifications } from '@mantine/notifications'
import { FilePlus2, FileText, LogOut, Trash2, Undo2, UserPlus } from 'lucide-react'
import { Fragment, useEffect, useState } from 'react'
import { api, openFile } from '../api'
import { plural } from '../utils/plural'

type RosterRow = {
  id: string; name: string; order_index: number; active: boolean
  arrived_at: string | null; left_at: string | null; copy_count: number
  missing_subjects: { id: string; title: string; status: string }[]
}
type Added = { assessment_id: string; copy_id: string; model: string; title: string }

// date locale (et non UTC) au format AAAA-MM-JJ
const today = () => new Date().toLocaleDateString('sv-SE')
const frDate = (iso: string) => iso.split('-').reverse().join('/')
const showError = (e: unknown) => notifications.show({ color: 'red', message: (e as Error).message })

export default function StudentRosterModal({ classId, className, opened, onClose, onChanged }: {
  classId: string | null; className?: string; opened: boolean; onClose: () => void; onChanged: () => void
}) {
  const [rows, setRows] = useState<RosterRow[]>([])
  const [names, setNames] = useState('')
  const [arrival, setArrival] = useState(today())
  const [leaving, setLeaving] = useState<string | null>(null)   // élève dont on saisit le départ
  const [departure, setDeparture] = useState(today())
  const [busy, setBusy] = useState(false)
  const [copiesFor, setCopiesFor] = useState<string | null>(null)   // élève dont on ajoute les copies
  const [added, setAdded] = useState<Record<string, Added[]>>({})   // copies ajoutées pendant la séance

  function load() {
    if (classId) api.get<RosterRow[]>(`/api/classes/${classId}/roster`).then(setRows).catch(showError)
  }
  useEffect(() => {
    if (!opened) return
    setNames(''); setArrival(today()); setLeaving(null); setDeparture(today())
    setCopiesFor(null); setAdded({})
    load()
  }, [opened, classId])

  useEffect(() => {
    if (!opened) return
    function onRosterChanged(event: Event) {
      if ((event as CustomEvent<string>).detail === classId) load()
    }
    window.addEventListener('mathprint:roster-changed', onRosterChanged)
    return () => window.removeEventListener('mathprint:roster-changed', onRosterChanged)
  }, [opened, classId])

  async function act(run: () => Promise<unknown>, message?: string) {
    setBusy(true)
    try {
      await run()
      if (message) notifications.show({ color: 'green', message })
      load(); onChanged()
    } catch (e) { showError(e) } finally { setBusy(false) }
  }

  const count = names.split('\n').filter((l) => l.trim()).length
  const present = rows.filter((r) => r.active)
  const departed = rows.filter((r) => !r.active)

  return (
    <Modal opened={opened} onClose={onClose} size="xl"
      title={<Text fw={650}>Gestion des élèves — {className}</Text>}>
      <Stack gap="md">
        <Stack gap={6}>
          <Text fw={600} size="sm">Arrivée</Text>
          <Text size="xs" c="dimmed">
            Un nom par ligne. Les élèves arrivés sont ajoutés en fin de liste et figureront dans les
            prochains sujets ; les sujets déjà générés ne changent pas.
          </Text>
          <Group align="flex-end" wrap="nowrap">
            <Textarea style={{ flex: 1 }} autosize minRows={2} maxRows={6} value={names}
              placeholder="Nom de l’élève" onChange={(e) => setNames(e.currentTarget.value)} />
            <TextInput type="date" label="Arrivé(e) le" w={160} value={arrival} max={today()}
              onChange={(e) => setArrival(e.currentTarget.value)} />
            <Button leftSection={<UserPlus size={15} />} disabled={!count || !arrival} loading={busy}
              onClick={() => act(async () => {
                await api.post(`/api/classes/${classId}/students/batch`, { text: names, arrived_at: arrival })
                setNames('')
              }, `${count} ${plural(count, 'élève(s) ajouté(s)')} — arrivée le ${frDate(arrival)}`)}>
              Ajouter
            </Button>
          </Group>
        </Stack>

        <Divider />

        <Stack gap={6}>
          <Text fw={600} size="sm">Dans la classe ({present.length})</Text>
          <ScrollArea.Autosize mah={340}>
            <Table verticalSpacing={4} highlightOnHover>
              <Table.Tbody>
                {present.map((r, index) => (<Fragment key={r.id}>
                  <Table.Tr>
                    <Table.Td w={36}><Text size="xs" c="dimmed">{index + 1}</Text></Table.Td>
                    <Table.Td><Text size="sm">{r.name}</Text></Table.Td>
                    <Table.Td w={150}>
                      {r.arrived_at && (
                        <Badge size="sm" variant="light" color="teal">arrivé(e) le {frDate(r.arrived_at)}</Badge>
                      )}
                    </Table.Td>
                    <Table.Td w={330} ta="right">
                      {leaving === r.id ? (
                        <Group gap={6} justify="flex-end" wrap="nowrap">
                          <TextInput type="date" size="xs" w={140} value={departure} max={today()}
                            min={r.arrived_at ?? undefined}
                            aria-label={`Date de départ de ${r.name}`}
                            onChange={(e) => setDeparture(e.currentTarget.value)} />
                          <Button size="compact-sm" color="orange" loading={busy} disabled={!departure}
                            onClick={() => act(async () => {
                              const res = await api.post<{ pending_assessments: string[] }>(
                                `/api/students/${r.id}/departure`, { left_at: departure })
                              setLeaving(null)
                              if (res.pending_assessments.length) notifications.show({
                                color: 'blue', autoClose: 10000,
                                message: `Sa feuille reste dans ${res.pending_assessments.join(', ')}, `
                                  + 'déjà généré : le lot imprimé ne change pas.',
                              })
                            }, `Départ de ${r.name} le ${frDate(departure)}`)}>
                            Confirmer le départ
                          </Button>
                          <Button size="compact-sm" variant="subtle" color="gray" onClick={() => setLeaving(null)}>
                            Annuler
                          </Button>
                        </Group>
                      ) : (
                        <Group gap={4} justify="flex-end" wrap="nowrap">
                          {(r.missing_subjects.length > 0 || (added[r.id]?.length ?? 0) > 0) && (
                            <Tooltip label="Sujets déjà générés sans sa feuille">
                              <Button size="compact-xs" variant={copiesFor === r.id ? 'filled' : 'light'}
                                leftSection={<FilePlus2 size={12} />}
                                onClick={() => setCopiesFor(copiesFor === r.id ? null : r.id)}>
                                Copies{r.missing_subjects.length ? ` (${r.missing_subjects.length})` : ''}
                              </Button>
                            </Tooltip>
                          )}
                          <Button size="compact-xs" variant="light" color="orange"
                            leftSection={<LogOut size={12} />}
                            onClick={() => { setLeaving(r.id); setDeparture(today()) }}>
                            Départ
                          </Button>
                          {r.copy_count === 0 && (
                            <Tooltip label="Erreur de saisie : supprimer cet élève (aucune copie)">
                              <ActionIcon variant="subtle" color="red" size="sm" loading={busy}
                                aria-label={`Supprimer ${r.name}`}
                                onClick={() => {
                                  if (window.confirm(`Supprimer ${r.name} ? (erreur de saisie, aucune copie)`))
                                    void act(() => api.del(`/api/students/${r.id}`), `${r.name} supprimé(e)`)
                                }}>
                                <Trash2 size={14} />
                              </ActionIcon>
                            </Tooltip>
                          )}
                        </Group>
                      )}
                    </Table.Td>
                  </Table.Tr>
                  {copiesFor === r.id && (
                    <Table.Tr>
                      <Table.Td />
                      <Table.Td colSpan={3}>
                        <Stack gap={4} py={4}>
                          <Text size="xs" c="dimmed">
                            Sa feuille reprend celle d’un camarade tiré au sort (mêmes exercices), à son
                            nom et avec ses propres codes. Elle s’ajoute en fin de lot : les feuilles
                            déjà imprimées ne changent pas. Imprimez-la seule.
                          </Text>
                          {(added[r.id] ?? []).map((x) => (
                            <Group key={x.copy_id} gap={6} wrap="nowrap">
                              <Badge size="sm" variant="light" color="teal">ajoutée</Badge>
                              <Text size="sm" style={{ flex: 1 }}>{x.title}</Text>
                              <Text size="xs" c="dimmed">feuille de {x.model}</Text>
                              <Button size="compact-xs" variant="light" leftSection={<FileText size={12} />}
                                onClick={() => openFile(`/api/assessments/${x.assessment_id}/copies/${x.copy_id}/pdf`).catch(showError)}>
                                Sa copie (PDF)
                              </Button>
                            </Group>
                          ))}
                          {r.missing_subjects.map((a) => (
                            <Group key={a.id} gap={6} wrap="nowrap">
                              <Text size="sm" style={{ flex: 1 }}>{a.title}</Text>
                              <Button size="compact-xs" loading={busy} leftSection={<FilePlus2 size={12} />}
                                onClick={() => act(async () => {
                                  const res = await api.post<Omit<Added, 'title'>>(
                                    `/api/students/${r.id}/late-copies`, { assessment_id: a.id })
                                  setAdded((prev) => ({ ...prev, [r.id]: [...(prev[r.id] ?? []), { ...res, title: a.title }] }))
                                }, `Copie de ${r.name} ajoutée à ${a.title}`)}>
                                Ajouter sa copie
                              </Button>
                            </Group>
                          ))}
                        </Stack>
                      </Table.Td>
                    </Table.Tr>
                  )}
                </Fragment>))}
              </Table.Tbody>
            </Table>
          </ScrollArea.Autosize>
          {present.length === 0 && <Text size="sm" c="dimmed" ta="center">Aucun élève dans la classe.</Text>}
        </Stack>

        {departed.length > 0 && (
          <Stack gap={6}>
            <Text fw={600} size="sm">Partis ({departed.length})</Text>
            <Text size="xs" c="dimmed">
              Leurs copies, leurs notes et leur suivi sont conservés ; ils ne figurent plus dans les
              prochains sujets.
            </Text>
            <Table verticalSpacing={4}>
              <Table.Tbody>
                {departed.map((r) => (
                  <Table.Tr key={r.id}>
                    <Table.Td><Text size="sm" c="dimmed">{r.name}</Text></Table.Td>
                    <Table.Td w={150}>
                      {r.arrived_at && (
                        <Text size="xs" c="dimmed">arrivé(e) le {frDate(r.arrived_at)}</Text>
                      )}
                    </Table.Td>
                    <Table.Td w={150}>
                      <Badge size="sm" variant="light" color="orange">
                        {r.left_at ? `parti(e) le ${frDate(r.left_at)}` : 'parti(e)'}
                      </Badge>
                    </Table.Td>
                    <Table.Td w={140} ta="right">
                      <Button size="compact-xs" variant="subtle" leftSection={<Undo2 size={12} />}
                        loading={busy}
                        onClick={() => act(() => api.del(`/api/students/${r.id}/departure`),
                          `${r.name} est de retour dans la classe`)}>
                        Réintégrer
                      </Button>
                    </Table.Td>
                  </Table.Tr>
                ))}
              </Table.Tbody>
            </Table>
          </Stack>
        )}
      </Stack>
    </Modal>
  )
}
