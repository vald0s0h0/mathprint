// Appréciations d'un devoir corrigé (menu du lot, onglets Correction et Atelier) :
// fiche imprimée (erreurs du devoir en cartes) ou lettre manuscrite, et bilan du
// professeur. Rien n'est rédigé sans ce bouton. Sur le Mac, la rédaction (claude -p)
// puis, pour la lettre, l'écriture à la main (API de ~/handwriting) partent aussitôt ;
// ailleurs, la relève automatique du Mac les prend dans les cinq minutes.
// Les versos s'impriment avec l'overlay (sujet recto seul) ; les feuilles séparées
// et le bilan de classe se téléchargent ici.
import { useCallback, useEffect, useState } from 'react'
import { Alert, Button, Checkbox, Group, Loader, Modal, Paper, Progress, Stack, Text } from '@mantine/core'
import { notifications } from '@mantine/notifications'
import { Download, PenLine } from 'lucide-react'
import { api, download } from '../api'

type Status = {
  copies: number
  done: number
  pending: number
  bilan: string[] | null
  bilan_pending: boolean
  running: boolean
  message: string
  runs_here: boolean
  started?: boolean
  rendu?: { manuscrit?: number; police?: number; feuilles?: number; versos?: number }
  feuilles_seules?: boolean
  options?: { manuscrit: boolean; compte_rendu: boolean }
}

const FORMULA = /^\s*\$\$(.+)\$\$\s*$/s

export default function AppreciationsModal({ assessmentId, opened, onClose, onChanged }: {
  assessmentId: string
  opened: boolean
  onClose: () => void
  onChanged?: () => void
}) {
  const [status, setStatus] = useState<Status | null>(null)
  const [busy, setBusy] = useState(false)
  const [manuscrit, setManuscrit] = useState(true)
  const [compteRendu, setCompteRendu] = useState(true)
  // les options déjà choisies pour ce devoir
  useEffect(() => {
    if (status?.options) { setManuscrit(status.options.manuscrit); setCompteRendu(status.options.compte_rendu) }
  }, [status?.options?.manuscrit, status?.options?.compte_rendu]) // eslint-disable-line react-hooks/exhaustive-deps

  const load = useCallback(async () => {
    try {
      setStatus(await api.get<Status>(`/api/assessments/${assessmentId}/appreciations`))
    } catch (e) {
      notifications.show({ color: 'red', message: (e as Error).message })
    }
  }, [assessmentId])

  useEffect(() => { if (opened) void load() }, [opened, load])
  // suivi tant que la rédaction tourne sur le Mac
  useEffect(() => {
    if (!opened || !status?.running) return
    const t = window.setInterval(() => { void load() }, 3000)
    return () => window.clearInterval(t)
  }, [opened, status?.running, load])
  // fin de rédaction : la ligne du lot repasse « copies en cours de rendu »
  const [wasRunning, setWasRunning] = useState(false)
  useEffect(() => {
    if (status?.running) setWasRunning(true)
    else if (wasRunning) { setWasRunning(false); onChanged?.() }
  }, [status?.running, wasRunning, onChanged])

  const start = async (redo: boolean, ecriture = false) => {
    setBusy(true)
    try {
      const s = await api.post<Status>(`/api/assessments/${assessmentId}/appreciations`,
        { redo, ecriture, manuscrit, compte_rendu: compteRendu })
      setStatus(s)
      // la rédaction tourne en arrière-plan : la fenêtre se ferme, la ligne du lot
      // (frise et bouton « Appréciations ») suit l'avancement
      notifications.show({
        color: 'blue',
        message: s.runs_here
          ? 'Appréciations lancées en arrière-plan : l\'avancement s\'affiche sur la ligne du lot.'
          : 'Demande enregistrée : le Mac la prendra dans les cinq minutes.',
      })
      onChanged?.()
      onClose()
    } catch (e) {
      notifications.show({ color: 'red', message: (e as Error).message })
    } finally {
      setBusy(false)
    }
  }

  const get = (name: string) => download(`/api/assessments/${assessmentId}/files/${name}`, name)
    .catch((e) => notifications.show({ color: 'red', message: (e as Error).message }))

  const s = status
  const nothingYet = s && !s.done && !s.pending && !s.running
  return (
    <Modal opened={opened} onClose={onClose} title="Appréciations" size="lg">
      {!s ? <Loader size="sm" /> : (
        <Stack gap="md">
          <Text size="sm" c="dimmed">
            Une fiche pour chaque élève : ce qui est réussi, puis les erreurs du devoir (la même liste
            pour toute la classe, au plus cinq), chacune faite, évitée ou pas observée, avec les numéros
            d'exercice de sa copie, une phrase courte et la règle à retenir ; enfin le point à travailler.
            Elle s'imprime au verso de la copie quand la dernière feuille a une face libre (le lot passe
            alors en recto-verso, et le recto l'annonce), sinon sur une feuille séparée.
          </Text>

          <Stack gap={6}>
            <Checkbox checked={manuscrit} disabled={s.running}
              onChange={(e) => setManuscrit(e.currentTarget.checked)}
              label="Lettre manuscrite (stylo bille rouge) à la place de la fiche"
              description="Une lettre en paragraphes, écrite à la main, sans les cartes d'erreurs. Changer ce choix réécrit les appréciations." />
            <Checkbox checked={compteRendu} disabled={s.running}
              onChange={(e) => setCompteRendu(e.currentTarget.checked)}
              label="Bilan de l'évaluation pour le professeur"
              description="Notes de la classe, les erreurs du devoir avec les élèves concernés et une piste pour la classe, les exercices à reprendre avec leur carte." />
          </Stack>

          {s.copies > 0 && (s.running || s.done > 0 || s.pending > 0) && (
            <Paper withBorder radius="md" p="sm" bg={s.running ? 'var(--mantine-color-blue-light)' : undefined}>
              <Group justify="space-between" mb={6} wrap="nowrap">
                <Group gap={8} wrap="nowrap">
                  {s.running && <Loader size={14} />}
                  <Text size="sm" fw={500}>
                    {s.running ? (s.message || 'Rédaction en cours…') : 'Appréciations'}
                  </Text>
                </Group>
                <Text size="sm" c="dimmed" style={{ fontVariantNumeric: 'tabular-nums', whiteSpace: 'nowrap' }}>
                  {s.done} / {s.copies} copie{s.copies > 1 ? 's' : ''} rédigée{s.copies > 1 ? 's' : ''}
                </Text>
              </Group>
              {/* tant qu'aucune copie n'est écrite (préparation des fiches), la barre défile */}
              <Progress size="sm" striped={s.running} animated={s.running}
                value={s.running && !s.done ? 100 : s.copies ? (100 * s.done) / s.copies : 0} />
            </Paper>
          )}
          {!s.running && s.message && <Text size="xs" c="dimmed">{s.message}</Text>}
          {!s.runs_here && s.pending > 0 && (
            <Alert color="blue" variant="light">
              {s.pending} copie{s.pending > 1 ? 's' : ''} en attente : le Mac les rédige et les écrit à la main
              dans les cinq minutes (il doit être allumé).
            </Alert>
          )}
          {s.feuilles_seules && (
            <Alert color="orange" variant="light">
              L'overlay est déjà imprimé en recto seul : les appréciations sortent sur des feuilles séparées.
            </Alert>
          )}
          {!s.running && !!s.rendu?.police && (
            <Alert color="orange" variant="light">
              {s.rendu.police} page{s.rendu.police > 1 ? 's' : ''} en police imprimée rouge : l'écriture
              manuscrite n'a pas répondu.
              {s.runs_here && (
                <Button size="xs" variant="light" color="orange" ml="sm" loading={busy}
                  onClick={() => start(false, true)}>Réécrire à la main</Button>
              )}
            </Alert>
          )}

          {s.bilan && (
            <Paper withBorder p="md" radius="md">
              <Text fw={600} size="sm" mb="xs">Bilan de l'évaluation</Text>
              <Stack gap={6} mah={320} style={{ overflowY: 'auto' }}>
                {s.bilan.map((p, i) => {
                  const m = FORMULA.exec(p)
                  const card = /^\[\[carte (e\d+)\]\]$/.exec(p)
                  if (card) return <Text key={i} size="xs" c="dimmed" fs="italic">Carte de l'exercice {card[1].slice(1)}</Text>
                  if (p.startsWith('## ')) return <Text key={i} size="sm" fw={700} mt={4}>{p.slice(3)}</Text>
                  return <Text key={i} size="sm" ta={m ? 'center' : undefined} ff={m ? 'monospace' : undefined}>{m ? m[1] : p}</Text>
                })}
              </Stack>
            </Paper>
          )}

          <Group justify="space-between">
            <Group gap="xs">
              {s.done > 0 && (
                <Button size="xs" variant="default" leftSection={<Download size={14} />}
                  onClick={() => get('appreciations_feuilles.pdf')}>Feuilles séparées (PDF)</Button>
              )}
              {s.bilan && (
                <Button size="xs" variant="default" leftSection={<Download size={14} />}
                  onClick={() => get('bilan_classe.pdf')}>Bilan (PDF)</Button>
              )}
            </Group>
            <Group gap="xs">
              {s.done > 0 && !s.running && (
                <Button size="xs" variant="subtle" loading={busy} onClick={() => start(true)}>Tout réécrire</Button>
              )}
              <Button size="xs" loading={busy && !s.running}
                leftSection={s.running ? <Loader size={12} color="currentColor" /> : <PenLine size={14} />}
                disabled={s.running || (!nothingYet && s.done === s.copies && !s.bilan_pending
                  && manuscrit === s.options?.manuscrit && compteRendu === s.options?.compte_rendu)}
                onClick={() => start(false)} data-testid="appreciations-start">
                {s.running ? 'Rédaction en cours…' : 'Rédiger les appréciations'}
              </Button>
            </Group>
          </Group>
        </Stack>
      )}
    </Modal>
  )
}
