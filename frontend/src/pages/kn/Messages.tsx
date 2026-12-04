// Onglet Admin « Messages » : ce que l'agent commercial propose, à valider d'un clic.
// Les données et l'agent vivent dans le dépôt entreprise (90-outils/messagerie), servis sous /kn.
import {
  Alert, Badge, Box, Button, Code, Group, Loader, Menu, Modal, Paper, ScrollArea, SegmentedControl, Select,
  Stack, Text, Textarea, TextInput, Title, Tooltip, UnstyledButton,
} from '@mantine/core'
import { notifications } from '@mantine/notifications'
import { Bot, NotebookPen, Play, RefreshCw, Sparkles } from 'lucide-react'
import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  CanalIcone, EditeurBrouillon, FicheCompte, Fil, Priorite, SignalerErreur, erreur,
} from './Composants'
import {
  LIBELLE_CANAL, heure, kn, type Brouillon, type CompteCourt, type Correctif, type Etat, type Fiche, type Message,
  type Retour, type Travail,
} from './knApi'
import { count, plural } from '../../utils/plural'

type Vue = 'a-valider' | 'programmes' | 'a-traiter' | 'recus' | 'envoyes' | 'activite' | 'retours'
type Element =
  | { type: 'brouillon'; b: Brouillon } | { type: 'message'; m: Message } | { type: 'travail'; t: Travail }
  | { type: 'correctif'; c: Correctif }

export default function Messages() {
  const [vue, setVue] = useState<Vue>('a-valider')
  const [etat, setEtat] = useState<Etat | null>(null)
  const [elements, setElements] = useState<Element[] | null>(null)
  const [retours, setRetours] = useState<Retour[]>([])
  const [sel, setSel] = useState<string | null>(null)
  const [comptes, setComptes] = useState<CompteCourt[]>([])
  const [noteOuverte, setNoteOuverte] = useState(false)
  const [indispo, setIndispo] = useState<string | null>(null)

  const chargerEtat = useCallback(() => {
    kn.etat().then((e) => { setEtat(e); setIndispo(null) })
      .catch((e) => setIndispo(e instanceof Error ? e.message : String(e)))
  }, [])

  const charger = useCallback(async () => {
    try {
      let els: Element[] = []
      if (vue === 'a-valider') els = (await kn.brouillons('a-valider,a-revoir,echec,en-revision,en-relecture')).map((b) => ({ type: 'brouillon', b }))
      if (vue === 'programmes') {
        const hier = Date.now() - 86_400_000
        els = (await kn.brouillons('programme,envoi-en-cours,planifie'))
          .filter((b) => b.statut === 'programme' || b.statut === 'envoi-en-cours' || new Date(b.creneau_debut || b.valide_le || 0).getTime() > hier)
          .map((b) => ({ type: 'brouillon', b }))
      }
      if (vue === 'envoyes') els = (await kn.brouillons('envoye')).map((b) => ({ type: 'brouillon', b }))
      if (vue === 'a-traiter' || vue === 'recus') els = (await kn.messages(vue)).map((m) => ({ type: 'message', m }))
      if (vue === 'activite') els = (await kn.travaux()).map((t) => ({ type: 'travail', t }))
      if (vue === 'retours') {
        const r = await kn.retours()
        setRetours(r.retours)
        els = r.correctifs.map((c) => ({ type: 'correctif', c }))
      }
      setElements(els)
      setSel((s) => (s && els.some((e) => cle(e) === s) ? s : els[0] ? cle(els[0]) : null))
    } catch (e) {
      setIndispo(e instanceof Error ? e.message : String(e))
      setElements([])
    }
  }, [vue])

  useEffect(() => { setElements(null); charger() }, [charger])
  useEffect(() => {
    chargerEtat()
    const t = window.setInterval(() => { chargerEtat(); charger() }, 20_000)
    return () => window.clearInterval(t)
  }, [chargerEtat, charger])
  useEffect(() => { kn.comptes().then(setComptes).catch(() => {}) }, [])

  // j / k : élément suivant / précédent (hors champ de saisie)
  useEffect(() => {
    function touche(e: KeyboardEvent) {
      const cible = e.target as HTMLElement
      if (['INPUT', 'TEXTAREA', 'SELECT'].includes(cible.tagName) || cible.isContentEditable || !elements?.length) return
      if (e.key !== 'j' && e.key !== 'k') return
      const i = elements.findIndex((x) => cle(x) === sel)
      const j = Math.min(elements.length - 1, Math.max(0, i + (e.key === 'j' ? 1 : -1)))
      setSel(cle(elements[j]))
    }
    window.addEventListener('keydown', touche)
    return () => window.removeEventListener('keydown', touche)
  }, [elements, sel])

  const apresAction = () => { charger(); chargerEtat() }
  const courant = elements?.find((e) => cle(e) === sel) || null
  const c = etat?.compteurs

  const donnees = [
    { value: 'a-valider', label: `À valider${c ? ` (${c.a_valider + c.echecs})` : ''}` },
    { value: 'programmes', label: `Programmés${c ? ` (${c.programmes})` : ''}` },
    { value: 'a-traiter', label: `À traiter${c?.a_traiter ? ` (${c.a_traiter})` : ''}` },
    { value: 'recus', label: 'Reçus' },
    { value: 'envoyes', label: 'Envoyés' },
    { value: 'activite', label: 'Activité' },
    { value: 'retours', label: `Retours${c?.retours ? ` (${c.retours})` : ''}` },
  ]

  return (
    <Stack gap="sm">
      <Group justify="space-between" wrap="nowrap">
        <Group gap="md" wrap="nowrap">
          <Title order={2}>Messages</Title>
          <Canaux etat={etat} />
          {etat?.travail_en_cours && (
            <Badge variant="light" color="violet" leftSection={<Loader size={10} color="violet" />}>
              agent : {etat.travail_en_cours.type}{etat.travail_en_cours.compte ? ` · ${etat.travail_en_cours.compte}` : ''}
            </Badge>
          )}
        </Group>
        <Group gap="xs" wrap="nowrap">
          <Objectifs />
          <Button size="xs" variant="light" leftSection={<NotebookPen size={14} />} onClick={() => setNoteOuverte(true)}>
            Noter un échange
          </Button>
          <Menu position="bottom-end" shadow="md">
            <Menu.Target><Button size="xs" variant="default" leftSection={<Play size={14} />}>Lancer</Button></Menu.Target>
            <Menu.Dropdown>
              <Menu.Item onClick={() => kn.revue().then((r) => notifications.show({ message: r.resultat })).catch(erreur)}>
                Revue des relances maintenant
              </Menu.Item>
              <Menu.Item onClick={() => kn.plan().then(() => notifications.show({ message: 'Plan de la semaine demandé' })).catch(erreur)}>
                Plan de la semaine (visites)
              </Menu.Item>
              <Menu.Item onClick={() => kn.correcteur().then(() => notifications.show({ message: 'Correcteur lancé' })).catch(erreur)}>
                Correcteur (erreurs signalées)
              </Menu.Item>
            </Menu.Dropdown>
          </Menu>
          <Tooltip label="Rafraîchir"><Button size="xs" variant="subtle" onClick={apresAction}><RefreshCw size={14} /></Button></Tooltip>
        </Group>
      </Group>

      {indispo && (
        <Alert color="red" variant="light" title="Service de messagerie indisponible">
          {indispo}. Sur le Mac : <Code>90-outils/kn messagerie etat</Code> dans ~/KiroNina.
        </Alert>
      )}

      <SegmentedControl size="xs" value={vue} onChange={(v) => setVue(v as Vue)} data={donnees} />

      <Box style={{ display: 'flex', gap: 12, height: 'calc(100vh - 200px)', minHeight: 420 }}>
        <Paper withBorder radius="md" style={{ width: 330, flexShrink: 0 }}>
          <ScrollArea h="100%" p={6}>
            {elements === null ? <Loader m="md" size="sm" /> : elements.length === 0
              ? <Text size="sm" c="dimmed" p="md">{VIDE[vue]}</Text>
              : <Stack gap={4}>{elements.map((e) => (
                <Ligne key={cle(e)} e={e} actif={cle(e) === sel} onClick={() => setSel(cle(e))} />))}</Stack>}
          </ScrollArea>
        </Paper>
        <Detail courant={courant} comptes={comptes} retours={retours} onAction={apresAction} />
      </Box>

      <NoteModal ouvert={noteOuverte} onClose={() => setNoteOuverte(false)} comptes={comptes} />
    </Stack>
  )
}

const VIDE: Record<Vue, string> = {
  'a-valider': 'Rien à valider. L’agent prépare les relances chaque matin à 6 h 45.',
  programmes: 'Aucun envoi programmé.', 'a-traiter': 'Aucun message en attente d’un agent.',
  recus: 'Aucun message reçu.', envoyes: 'Aucun envoi.', activite: 'Aucune activité.', retours: 'Aucun correctif proposé.',
}

function cle(e: Element): string {
  return e.type === 'brouillon' ? `b${e.b.id}` : e.type === 'message' ? `m${e.m.id}` : e.type === 'travail' ? `t${e.t.id}` : `c${e.c.id}`
}

function Canaux({ etat }: { etat: Etat | null }) {
  if (!etat) return null
  return (
    <Group gap={4}>
      {etat.canaux.map((c) => (
        <Tooltip key={c.canal} label={c.detail}>
          <Badge size="sm" variant="dot" color={c.ok ? 'teal' : c.actif ? 'red' : 'gray'}>{LIBELLE_CANAL[c.canal] || c.canal}</Badge>
        </Tooltip>
      ))}
    </Group>
  )
}

function Objectifs() {
  const [o, setO] = useState<Awaited<ReturnType<typeof kn.objectifs>> | null>(null)
  useEffect(() => { kn.objectifs().then(setO).catch(() => {}) }, [])
  if (!o) return null
  const sem = (o.objectifs.semaine || {}) as Record<string, number>
  return (
    <Tooltip multiline w={280} label={`Semaine du ${o.semaine_du.slice(8, 10)}/${o.semaine_du.slice(5, 7)} · objectifs : `
      + `${sem.premiers_contacts ?? '?'} premiers contacts, ${sem.rdv_direction ?? '?'} RV direction, ${sem.essais_proposes ?? '?'} ${plural(sem.essais_proposes ?? 0, 'essai(s) proposé(s)')} (00-direction/parametres.yaml)`}>
      <Text size="xs" c="dimmed">
        {o.realise.messages_envoyes} envoyés · {o.realise.reponses_recues} réponses · {o.realise.rdv_planifies}/{sem.rdv_direction ?? '?'} RV
      </Text>
    </Tooltip>
  )
}

function Ligne({ e, actif, onClick }: { e: Element; actif: boolean; onClick: () => void }) {
  const style = { borderRadius: 8, padding: 8, background: actif ? 'var(--mantine-color-default-hover)' : undefined, width: '100%' }
  if (e.type === 'brouillon') {
    const b = e.b
    return (
      <UnstyledButton onClick={onClick} style={style}>
        <Group gap={6} wrap="nowrap" mb={2}>
          <Priorite p={b.priorite} />
          <CanalIcone canal={b.canal} />
          <Text size="sm" fw={600} lineClamp={1} style={{ flex: 1 }}>{b.compte_nom || b.destinataire || 'Sans compte'}</Text>
          {b.statut === 'echec' && <Badge size="xs" color="red">échec</Badge>}
          {b.statut === 'a-revoir' && <Badge size="xs" color="yellow">à revoir</Badge>}
          {b.statut === 'en-revision' && <Badge size="xs" color="violet">l’agent refait</Badge>}
          {b.statut === 'en-relecture' && <Badge size="xs" color="violet">l’agent relit</Badge>}
          {b.statut === 'envoi-en-cours' && <Badge size="xs" color="blue">attente de l’accusé WhatsApp</Badge>}
          {b.statut === 'echec' && <Badge size="xs" color="red">non parti</Badge>}
        </Group>
        <Text size="xs" c="dimmed" lineClamp={2}>{b.objet ? `${b.objet} · ` : ''}{b.texte}</Text>
        <Text size="10px" c="dimmed" mt={2}>
          {b.contact_nom ? `${b.contact_nom} · ` : ''}
          {b.statut === 'programme' ? `part ${heure(b.envoi_effectif)}`
            : b.creneau_debut ? heure(b.creneau_debut)
              : b.statut === 'envoye' ? `envoyé ${heure(b.envoye_le)}` : b.envoi_prevu ? `prévu ${heure(b.envoi_prevu)}` : b.repond_a ? 'réponse' : ''}
        </Text>
      </UnstyledButton>
    )
  }
  if (e.type === 'message') {
    const m = e.m
    return (
      <UnstyledButton onClick={onClick} style={style}>
        <Group gap={6} wrap="nowrap" mb={2}>
          {m.urgence && <Priorite p={m.urgence} />}
          <CanalIcone canal={m.canal} />
          <Text size="sm" fw={600} lineClamp={1} style={{ flex: 1 }}>{m.compte_nom || m.nom || m.adresse}</Text>
          {m.categorie && <Badge size="xs" variant="light">{m.categorie}</Badge>}
          {m.statut === 'ignore' && <Badge size="xs" color="gray">ignoré par le tri</Badge>}
        </Group>
        <Text size="xs" c="dimmed" lineClamp={2}>{m.resume || m.transcription || m.texte}</Text>
        <Text size="10px" c="dimmed" mt={2}>{heure(m.date)}</Text>
      </UnstyledButton>
    )
  }
  if (e.type === 'travail') {
    const t = e.t
    return (
      <UnstyledButton onClick={onClick} style={style}>
        <Group gap={6} wrap="nowrap" mb={2}>
          <Bot size={14} />
          <Text size="sm" fw={600} style={{ flex: 1 }}>{t.type}{t.compte ? ` · ${t.compte}` : ''}</Text>
          <Badge size="xs" color={t.statut === 'echec' ? 'red' : t.statut === 'fait' ? 'teal' : 'gray'}>{t.statut}</Badge>
        </Group>
        <Text size="xs" c="dimmed" lineClamp={2}>{t.erreur || t.resume}</Text>
        <Text size="10px" c="dimmed" mt={2}>{heure(t.fin || t.cree)}{t.fichiers.length ? ` · ${count(t.fichiers.length, 'fichier(s)')}` : ''}</Text>
      </UnstyledButton>
    )
  }
  const c = e.c
  return (
    <UnstyledButton onClick={onClick} style={style}>
      <Group gap={6} wrap="nowrap" mb={2}>
        <Sparkles size={14} />
        <Text size="sm" fw={600} style={{ flex: 1 }}>Correctif {c.id}</Text>
        <Badge size="xs" color={c.statut === 'propose' ? 'orange' : c.statut === 'applique' ? 'teal' : 'gray'}>{c.statut}</Badge>
      </Group>
      <Text size="xs" c="dimmed" lineClamp={2}>{c.resume}</Text>
    </UnstyledButton>
  )
}

// -- panneau de détail -----------------------------------------------------------------------------
function Detail({ courant, comptes, retours, onAction }: {
  courant: Element | null; comptes: CompteCourt[]; retours: Retour[]; onAction: () => void
}) {
  const [donnees, setDonnees] = useState<{ fil: Message[]; fiche: Fiche | null; b?: Brouillon; travail?: Travail | null } | null>(null)
  const [diffs, setDiffs] = useState<Record<string, string> | null>(null)
  const cleCourante = courant ? cle(courant) : null

  useEffect(() => {
    setDonnees(null); setDiffs(null)
    if (!courant) return
    let actif = true
    const fini = (d: typeof donnees) => { if (actif) setDonnees(d) }
    if (courant.type === 'brouillon') {
      kn.brouillon(courant.b.id).then((r) => fini({ fil: r.fil, fiche: r.fiche, b: r.brouillon, travail: r.travail })).catch(erreur)
    } else if (courant.type === 'message') {
      const m = courant.m
      if (m.compte) kn.compte(m.compte).then((r) => fini({ fil: r.fil, fiche: r.fiche })).catch(erreur)
      else kn.fil(null, m.fil).then((fil) => fini({ fil, fiche: null })).catch(erreur)
    } else if (courant.type === 'travail') {
      kn.travail(courant.t.id).then((t) => { if (actif) setDiffs((t.fichiers || {}) as Record<string, string>) }).catch(erreur)
      if (courant.t.compte) kn.compte(courant.t.compte).then((r) => fini({ fil: [], fiche: r.fiche })).catch(() => {})
    }
    return () => { actif = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cleCourante])

  if (!courant) return <Box style={{ flex: 1 }} />

  const centre = (() => {
    if (courant.type === 'correctif') return <Correctif c={courant.c} retours={retours} onAction={onAction} />
    if (courant.type === 'travail') {
      const t = courant.t
      return (
        <Stack gap="xs">
          <Group justify="space-between">
            <Title order={4}>Travail {t.id} · {t.type}</Title>
            <SignalerErreur cible="travail" id={t.id} label="Erreur" />
          </Group>
          <Text size="sm">{t.resume}</Text>
          {t.erreur && <Alert color="red" p={6}><Text size="xs">{t.erreur}</Text></Alert>}
          <Text size="xs" c="dimmed">{t.agent} · {heure(t.debut)} → {heure(t.fin, false)}{t.cout ? ` · ${t.cout.toFixed(2)} $ (équivalent API)` : ''}</Text>
          {diffs && Object.entries(diffs).map(([f, d]) => (
            <div key={f}><Text size="xs" fw={600}>{f}</Text><Diff texte={d} /></div>
          ))}
        </Stack>
      )
    }
    if (!donnees) return <Loader size="sm" />
    if (courant.type === 'brouillon' && donnees.b) {
      const b = donnees.b
      return (
        <Stack gap="sm">
          {donnees.travail?.resume && (
            <Paper p={8} radius="sm" bg="var(--mantine-color-violet-light)">
              <Group gap={6} wrap="nowrap" align="flex-start">
                <Bot size={15} style={{ flexShrink: 0, marginTop: 2 }} />
                <Text size="xs">{donnees.travail.resume}
                  {donnees.travail.fichiers?.length ? ` · fichiers : ${donnees.travail.fichiers.join(', ')}` : ''}</Text>
              </Group>
            </Paper>
          )}
          <Fil messages={donnees.fil} apercu={['a-valider', 'a-revoir', 'echec'].includes(b.statut) ? b : null} />
          <Paper withBorder p="sm" radius="md">
            <Group gap={6} mb="xs"><CanalIcone canal={b.canal} /><Text fw={600} size="sm">
              {LIBELLE_CANAL[b.canal]} · {b.contact_nom || b.destinataire || b.compte_nom || ''}</Text></Group>
            <EditeurBrouillon b={b} onFini={onAction} />
          </Paper>
        </Stack>
      )
    }
    if (courant.type === 'message') return <ActionsMessage m={courant.m} fil={donnees.fil} comptes={comptes} onAction={onAction} />
    return null
  })()

  return (
    <>
      <Paper withBorder radius="md" style={{ flex: 1, minWidth: 0 }}>
        <ScrollArea h="100%" p="sm">{centre}</ScrollArea>
      </Paper>
      {(courant.type === 'brouillon' || courant.type === 'message' || courant.type === 'travail') && (
        <Paper withBorder radius="md" style={{ width: 340, flexShrink: 0 }} visibleFrom="lg">
          <ScrollArea h="100%" p="sm">
            {donnees ? <FicheCompte fiche={donnees.fiche} /> : <Loader size="sm" />}
            {donnees?.fiche && <Demande compte={donnees.fiche.id} />}
          </ScrollArea>
        </Paper>
      )}
    </>
  )
}

function ActionsMessage({ m, fil, comptes, onAction }: { m: Message; fil: Message[]; comptes: CompteCourt[]; onAction: () => void }) {
  const [compte, setCompte] = useState<string | null>(m.compte)
  const options = useMemo(() => comptes.map((c) => ({ value: c.id, label: `${c.nom_court} (${c.etape || c.type})` })), [comptes])
  const act = (p: Promise<unknown>, msg: string) => p.then(() => { notifications.show({ message: msg }); onAction() }).catch(erreur)
  return (
    <Stack gap="sm">
      <Fil messages={fil} />
      {m.statut === 'a-traiter' && (
        <Paper withBorder p="sm" radius="md">
          <Text size="sm" mb={6}>
            Classé <b>{m.categorie}</b> : aucun agent ne traite encore cette catégorie.{m.resume ? ` ${m.resume}` : ''}
          </Text>
          <Group gap="xs" align="flex-end">
            {!m.compte && (
              <Select size="xs" searchable label="Rattacher à un compte" data={options} value={compte} onChange={setCompte} w={280} />
            )}
            {!m.compte && compte && <Button size="xs" onClick={() => act(kn.rattacher(m.id, compte), 'Rattaché ; l’agent traite le message')}>Rattacher</Button>}
            <Button size="xs" variant="light" onClick={() => act(kn.statutMessage(m.id, 'commercial'), 'Confié à l’agent commercial')}>
              Traiter comme commercial
            </Button>
            <Button size="xs" variant="default" onClick={() => act(kn.statutMessage(m.id, 'traite'), 'Marqué traité')}>Traité</Button>
            <Button size="xs" variant="subtle" color="gray" onClick={() => act(kn.statutMessage(m.id, 'ignore'), 'Ignoré')}>Ignorer</Button>
            <SignalerErreur cible="message" id={m.id} />
          </Group>
        </Paper>
      )}
      {m.statut !== 'a-traiter' && (
        <Group gap="xs"><Text size="xs" c="dimmed">Statut : {m.statut}</Text><SignalerErreur cible="message" id={m.id} label="Mauvais tri ?" /></Group>
      )}
    </Stack>
  )
}

function Demande({ compte }: { compte: string }) {
  const [texte, setTexte] = useState('')
  return (
    <Group gap={4} mt="md" wrap="nowrap">
      <TextInput size="xs" style={{ flex: 1 }} placeholder="Demander à l’agent (« propose une relance par vocal »)"
        value={texte} onChange={(e) => setTexte(e.currentTarget.value)}
        onKeyDown={(e) => { if (e.key === 'Enter' && texte.trim()) kn.demande(compte, texte).then(() => { setTexte(''); notifications.show({ message: 'Demande transmise à l’agent' }) }).catch(erreur) }} />
    </Group>
  )
}

function Correctif({ c, retours, onAction }: { c: Correctif; retours: Retour[]; onAction: () => void }) {
  const ids: number[] = JSON.parse(c.retours || '[]')
  const lies = retours.filter((r) => ids.includes(r.id))
  const act = (p: Promise<unknown>, msg: string) => p.then(() => { notifications.show({ message: msg }); onAction() }).catch(erreur)
  return (
    <Stack gap="sm">
      <Title order={4}>Correctif {c.id}</Title>
      <Text size="sm">{c.resume}</Text>
      {lies.length > 0 && (
        <Paper withBorder p={6} radius="sm">
          <Text size="xs" fw={700}>Erreurs signalées</Text>
          {lies.map((r) => <Text key={r.id} size="xs">#{r.id} · {r.categorie} · {r.cible_type} {r.cible_id} · {r.texte}</Text>)}
        </Paper>
      )}
      {c.diff ? <Diff texte={c.diff} /> : <Text size="xs" c="dimmed">Aucune modification proposée.</Text>}
      {c.statut === 'propose' && c.diff && (
        <Group>
          <Button color="teal" onClick={() => act(kn.appliquer(c.id), 'Correctif appliqué (service relancé si du code a changé)')}>Appliquer</Button>
          <Button variant="default" onClick={() => act(kn.rejeter(c.id), 'Correctif rejeté')}>Rejeter</Button>
        </Group>
      )}
    </Stack>
  )
}

function Diff({ texte }: { texte: string }) {
  return (
    <Code block style={{ fontSize: 11, maxHeight: 420, overflow: 'auto' }}>
      {texte.split('\n').map((l, i) => (
        <div key={i} style={{
          color: l.startsWith('+') && !l.startsWith('+++') ? 'var(--mantine-color-teal-7)'
            : l.startsWith('-') && !l.startsWith('---') ? 'var(--mantine-color-red-7)' : l.startsWith('@@') ? 'var(--mantine-color-blue-6)' : undefined,
        }}>{l || ' '}</div>
      ))}
    </Code>
  )
}

function NoteModal({ ouvert, onClose, comptes }: { ouvert: boolean; onClose: () => void; comptes: CompteCourt[] }) {
  const [compte, setCompte] = useState<string | null>(null)
  const [texte, setTexte] = useState('')
  const options = useMemo(() => comptes.map((c) => ({ value: c.id, label: c.nom_court })), [comptes])
  async function envoyer() {
    try {
      await kn.note(compte, texte)
      notifications.show({ message: 'Noté : l’agent met la fiche à jour et propose la suite' })
      setTexte(''); setCompte(null); onClose()
    } catch (e) { erreur(e) }
  }
  return (
    <Modal opened={ouvert} onClose={onClose} title="Noter un échange (appel, visite, rencontre)" size="lg">
      <Stack>
        <Select searchable label="Compte" data={options} value={compte} onChange={setCompte} placeholder="Établissement ou tutelle" />
        <Textarea autosize minRows={4} label="Ce qui s’est passé" value={texte} onChange={(e) => setTexte(e.currentTarget.value)}
          placeholder="Appelé M. Kabi : d’accord pour l’essai en 3e B, veut voir la directrice d’abord. Rappeler lundi."
          onKeyDown={(e) => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) envoyer() }} />
        <Group justify="flex-end"><Button onClick={envoyer} disabled={!texte.trim()}>Envoyer à l’agent</Button></Group>
      </Stack>
    </Modal>
  )
}

