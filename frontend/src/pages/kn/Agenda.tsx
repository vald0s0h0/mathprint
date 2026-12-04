// Onglet Admin « Agenda » : visites et rendez-vous. Gris = Calendrier du Mac (occupé),
// vert = Kiro & Nina (validé), orange pointillé = proposé par l'agent (à valider, déplaçable),
// bleu = tâches du jour (taches.md). Heure d'Abidjan (UTC+0 toute l'année).
import type { DateSelectArg, DatesSetArg, EventClickArg, EventDropArg, EventInput } from '@fullcalendar/core'
import frLocale from '@fullcalendar/core/locales/fr'
import dayGridPlugin from '@fullcalendar/daygrid'
import interactionPlugin, { type EventResizeDoneArg } from '@fullcalendar/interaction'
import FullCalendar from '@fullcalendar/react'
import timeGridPlugin from '@fullcalendar/timegrid'
import {
  Alert, Box, Button, Drawer, Group, Loader, Modal, Paper, ScrollArea, SegmentedControl, Select, Stack, Text, Textarea,
  TextInput, Title, UnstyledButton,
} from '@mantine/core'
import { notifications } from '@mantine/notifications'
import { MapPin } from 'lucide-react'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { EditeurBrouillon, FicheCompte, erreur } from './Composants'
import {
  depuisChamp, heure, kn, versChamp, type Brouillon, type CompteCourt, type EvtAgenda, type Fiche, type TacheAgenda,
} from './knApi'

const COULEURS = { occupe: '#868e96', kn: '#0ca678', propose: '#f08c00', tache: '#4c6ef5' }

export default function Agenda() {
  const [plage, setPlage] = useState<{ du: string; au: string } | null>(null)
  const [evts, setEvts] = useState<EvtAgenda[]>([])
  const [taches, setTaches] = useState<TacheAgenda[]>([])
  const [alerte, setAlerte] = useState<string | null>(null)
  const [creneaux, setCreneaux] = useState<{ debut: string; fin: string }[]>([])
  const [ouvert, setOuvert] = useState<number | null>(null)
  const [proposer, setProposer] = useState<{ debut: string; fin: string } | null>(null)
  const [comptes, setComptes] = useState<CompteCourt[]>([])

  const charger = useCallback(() => {
    if (!plage) return
    kn.agenda(plage.du, plage.au).then((r) => { setEvts(r.evenements); setTaches(r.taches); setAlerte(r.erreur) }).catch(erreur)
    kn.creneaux('visite', 8).then(setCreneaux).catch(() => {})
  }, [plage])
  useEffect(() => { charger() }, [charger])
  useEffect(() => { kn.comptes().then(setComptes).catch(() => {}) }, [])

  const events: EventInput[] = useMemo(() => [
    ...evts.map((e) => ({
      id: e.id, title: e.titre, start: e.debut, end: e.fin, allDay: e.journee,
      backgroundColor: COULEURS[e.type], borderColor: COULEURS[e.type],
      editable: e.type === 'propose', classNames: e.type === 'propose' ? ['kn-propose'] : [],
      extendedProps: { brouillon: e.brouillon, type: e.type },
    })),
    ...taches.map((t, i) => ({
      id: `tache-${i}`, title: `${t.heure ? t.heure + ' ' : ''}${t.attente ? '⏳ ' : ''}${t.texte}`, start: t.date, allDay: true,
      backgroundColor: COULEURS.tache, borderColor: COULEURS.tache, editable: false, extendedProps: { type: 'tache' },
    })),
  ], [evts, taches])

  const proposes = evts.filter((e) => e.type === 'propose')

  async function deplacer(arg: EventDropArg | EventResizeDoneArg) {
    const id = arg.event.extendedProps.brouillon as number | undefined
    if (!id || !arg.event.start) return arg.revert()
    try {
      await kn.modifier(id, { creneau_debut: arg.event.start.toISOString(), creneau_fin: (arg.event.end || arg.event.start).toISOString() })
      notifications.show({ message: `Créneau déplacé : ${heure(arg.event.start.toISOString())}` })
      charger()
    } catch (e) { arg.revert(); erreur(e) }
  }

  return (
    <Stack gap="sm">
      <style>{`.kn-propose { border-style: dashed !important; border-width: 2px !important; opacity: .92 }
        .kn-agenda .fc { --fc-border-color: var(--mantine-color-default-border); --fc-page-bg-color: var(--mantine-color-body);
          --fc-neutral-bg-color: var(--mantine-color-default-hover); --fc-today-bg-color: var(--mantine-color-yellow-light);
          --fc-list-event-hover-bg-color: var(--mantine-color-default-hover); font-size: 13px }`}</style>
      <Group justify="space-between">
        <Title order={2}>Agenda</Title>
        <Text size="xs" c="dimmed">Heure d’Abidjan · glisser une proposition orange pour la déplacer · sélectionner un créneau vide pour proposer une visite</Text>
      </Group>
      {alerte && <Alert color="yellow" variant="light" p={8}><Text size="xs">{alerte} : seuls les rendez-vous de la messagerie sont affichés.
        Autoriser une fois : <b>~/KiroNina-data/messagerie/bin/kn-agenda acces</b> dans le Terminal.</Text></Alert>}
      <Box style={{ display: 'flex', gap: 12 }}>
        <Paper withBorder radius="md" p="xs" className="kn-agenda" style={{ flex: 1, minWidth: 0 }}>
          <FullCalendar
            plugins={[timeGridPlugin, dayGridPlugin, interactionPlugin]}
            initialView="timeGridWeek" locale={frLocale} timeZone="UTC" firstDay={1} hiddenDays={[0]}
            slotMinTime="07:00:00" slotMaxTime="19:30:00" scrollTime="08:00:00" nowIndicator allDaySlot
            headerToolbar={{ left: 'prev,next today', center: 'title', right: 'timeGridWeek,dayGridMonth' }}
            height="calc(100vh - 190px)" events={events} selectable selectMirror editable
            datesSet={(a: DatesSetArg) => setPlage({ du: a.start.toISOString(), au: a.end.toISOString() })}
            eventClick={(a: EventClickArg) => {
              const id = a.event.extendedProps.brouillon as number | undefined
              if (id) setOuvert(id)
              else if (a.event.extendedProps.type === 'tache') notifications.show({ message: a.event.title })
            }}
            eventDrop={deplacer} eventResize={deplacer}
            select={(a: DateSelectArg) => { if (!a.allDay) setProposer({ debut: a.start.toISOString(), fin: a.end.toISOString() }) }}
          />
        </Paper>
        <Paper withBorder radius="md" p="sm" style={{ width: 280, flexShrink: 0 }} visibleFrom="md">
          <ScrollArea h="calc(100vh - 210px)">
            <Text size="sm" fw={700} mb={6}>Proposées par l’agent ({proposes.length})</Text>
            <Stack gap={4} mb="md">
              {proposes.length === 0 && <Text size="xs" c="dimmed">Aucune visite en attente cette semaine.</Text>}
              {proposes.map((e) => (
                <UnstyledButton key={e.id} onClick={() => setOuvert(e.brouillon!)} p={6} style={{ borderRadius: 6, border: `1px dashed ${COULEURS.propose}` }}>
                  <Text size="xs" fw={600}>{e.titre}</Text><Text size="xs" c="dimmed">{heure(e.debut)}</Text>
                </UnstyledButton>
              ))}
            </Stack>
            <Text size="sm" fw={700} mb={6}>Créneaux libres pour une visite</Text>
            <Stack gap={4}>
              {creneaux.map((c) => (
                <UnstyledButton key={c.debut} onClick={() => setProposer(c)} p={6} style={{ borderRadius: 6 }}>
                  <Group gap={6}><MapPin size={12} /><Text size="xs">{heure(c.debut)}</Text></Group>
                </UnstyledButton>
              ))}
            </Stack>
          </ScrollArea>
        </Paper>
      </Box>
      <DrawerBrouillon id={ouvert} onClose={() => setOuvert(null)} onFini={() => { setOuvert(null); charger() }} />
      <Proposer creneau={proposer} comptes={comptes} onClose={() => setProposer(null)} onFini={() => { setProposer(null); charger() }} />
    </Stack>
  )
}

function DrawerBrouillon({ id, onClose, onFini }: { id: number | null; onClose: () => void; onFini: () => void }) {
  const [d, setD] = useState<{ brouillon: Brouillon; fiche: Fiche | null } | null>(null)
  useEffect(() => { setD(null); if (id) kn.brouillon(id).then(setD).catch(erreur) }, [id])
  return (
    <Drawer opened={id !== null} onClose={onClose} position="right" size="lg" title={d ? `${d.brouillon.canal} · ${d.brouillon.compte_nom || ''}` : ''}>
      {!d ? <Loader size="sm" /> : (
        <Stack>
          <EditeurBrouillon b={d.brouillon} onFini={onFini} />
          <FicheCompte fiche={d.fiche} />
        </Stack>
      )}
    </Drawer>
  )
}

function Proposer({ creneau, comptes, onClose, onFini }: {
  creneau: { debut: string; fin: string } | null; comptes: CompteCourt[]; onClose: () => void; onFini: () => void
}) {
  const [compte, setCompte] = useState<string | null>(null)
  const [canal, setCanal] = useState<'visite' | 'appel'>('visite')
  const [texte, setTexte] = useState('')
  const [debut, setDebut] = useState('')
  const [fin, setFin] = useState('')
  useEffect(() => { if (creneau) { setDebut(versChamp(creneau.debut)); setFin(versChamp(creneau.fin)) } }, [creneau])
  const options = useMemo(() => comptes.map((c) => ({ value: c.id, label: `${c.nom_court}${c.commune ? ` · ${c.commune}` : ''}` })), [comptes])
  async function creer(planifier: boolean) {
    try {
      const b = await kn.creer({ compte, canal, texte: texte || (canal === 'visite' ? 'Visite' : 'Appel'),
        objet: texte.split('\n')[0].slice(0, 80) || null, creneau_debut: depuisChamp(debut), creneau_fin: depuisChamp(fin) })
      if (planifier) await kn.valider(b.id, {})
      notifications.show({ message: planifier ? 'Planifié (tâche et Calendrier)' : 'Proposition ajoutée' })
      setTexte(''); setCompte(null); onFini()
    } catch (e) { erreur(e) }
  }
  return (
    <Modal opened={!!creneau} onClose={onClose} title="Proposer une visite ou un appel">
      <Stack>
        <SegmentedControl value={canal} onChange={(v) => setCanal(v as 'visite' | 'appel')} data={[{ value: 'visite', label: 'Visite' }, { value: 'appel', label: 'Appel' }]} />
        <Select searchable label="Compte" data={options} value={compte} onChange={setCompte} />
        <Group grow>
          <TextInput type="datetime-local" label="Début" value={debut} onChange={(e) => setDebut(e.currentTarget.value)} />
          <TextInput type="datetime-local" label="Fin" value={fin} onChange={(e) => setFin(e.currentTarget.value)} />
        </Group>
        <Textarea autosize minRows={3} label="Objectif" value={texte} onChange={(e) => setTexte(e.currentTarget.value)}
          placeholder="Rencontrer la directrice, proposer l’essai ; apporter la fiche et deux copies." />
        <Group justify="flex-end">
          <Button variant="default" onClick={() => creer(false)} disabled={!compte}>Proposer seulement</Button>
          <Button color="teal" onClick={() => creer(true)} disabled={!compte}>Planifier</Button>
        </Group>
      </Stack>
    </Modal>
  )
}
