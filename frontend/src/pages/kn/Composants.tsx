// Briques partagées des onglets Messages et Agenda : icônes de canal, fil de conversation,
// fiche du compte, éditeur de brouillon, signalement d'erreur.
import {
  ActionIcon, Alert, Anchor, Badge, Box, Button, Checkbox, Chip, Divider, Group, Paper, Popover, Radio, Select,
  Stack, Text, TextInput, Textarea, Timeline, Title, Tooltip,
} from '@mantine/core'
import { notifications } from '@mantine/notifications'
import {
  Ban, CheckCheck, Check, Clock, Flag, Hourglass, Mail, MapPin, MessageCircle, MessageSquareText, Mic, NotebookPen,
  PenLine, Phone, PhoneCall, Send, Star, Undo2,
} from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { useAuthenticatedImageUrl } from '../../components/AuthImg'
import MarkdownView from '../../components/MarkdownView'
import {
  CATEGORIES_ERREUR, LIBELLE_CANAL, MANUELS, depuisChamp, heure, kn, versChamp,
  type Brouillon, type Canal, type Fiche, type Message,
} from './knApi'
import { count } from '../../utils/plural'

export function erreur(e: unknown) {
  notifications.show({ color: 'red', message: e instanceof Error ? e.message : String(e) })
}

const ICONES: Record<string, typeof Mail> = {
  whatsapp: MessageCircle, vocal: Mic, email: Mail, sms: MessageSquareText, appel: Phone, courrier: PenLine,
  visite: MapPin, telegram: Send, note: NotebookPen, telephone: PhoneCall,
}
export function CanalIcone({ canal, size = 15 }: { canal: string; size?: number }) {
  const I = ICONES[canal] || MessageCircle
  return <Tooltip label={LIBELLE_CANAL[canal] || canal}><span style={{ display: 'inline-flex' }}><I size={size} /></span></Tooltip>
}

export const COULEUR_PRIORITE: Record<number, string> = { 1: 'red', 2: 'orange', 3: 'blue', 4: 'gray' }
export function Priorite({ p }: { p: number }) {
  return <Badge size="xs" variant="filled" color={COULEUR_PRIORITE[p] || 'gray'}>P{p}</Badge>
}

// -- audio protégé (vocal reçu) ------------------------------------------------------------------
function Audio({ id }: { id: string }) {
  const { url } = useAuthenticatedImageUrl(kn.media(id))
  return url ? <audio controls src={url} style={{ height: 32, maxWidth: '100%' }} /> : <Text size="xs" c="dimmed">vocal…</Text>
}

function Livraison({ l }: { l: string | null }) {
  if (!l) return null
  if (l === 'read' || l === 'played') return <CheckCheck size={13} color="var(--mantine-color-blue-6)" />
  if (l === 'delivered') return <CheckCheck size={13} />
  if (l === 'error') return <Ban size={13} color="red" />
  return <Check size={13} />
}

// -- fil de conversation -------------------------------------------------------------------------
export function Fil({ messages, apercu }: { messages: Message[]; apercu?: Brouillon | null }) {
  if (!messages.length && !apercu) return <Text size="sm" c="dimmed">Aucun échange enregistré dans la messagerie.</Text>
  return (
    <Stack gap={6}>
      {messages.map((m) => {
        const sortant = m.sens === 'sortant'
        const note = m.sens === 'note'
        return (
          <Box key={m.id} style={{ alignSelf: note ? 'center' : sortant ? 'flex-end' : 'flex-start', maxWidth: '85%' }}>
            <Paper p="xs" radius="md" withBorder={!sortant}
              bg={note ? 'var(--mantine-color-yellow-light)' : sortant ? 'var(--mantine-color-teal-light)' : undefined}>
              <Group gap={6} mb={2} wrap="nowrap">
                <CanalIcone canal={m.canal} size={12} />
                <Text size="xs" c="dimmed">
                  {note ? 'Note d’Etienne' : sortant ? (m.origine === 'messagerie' ? 'Envoyé' : 'Etienne (à la main)') : (m.nom || m.adresse)}
                  {' · '}{heure(m.date)}
                </Text>
                {sortant && <Livraison l={m.livraison} />}
              </Group>
              {m.objet && <Text size="xs" fw={600}>{m.objet}</Text>}
              {m.media_type === 'audio' && m.media && <Audio id={m.id} />}
              {m.transcription && <Text size="sm" fs="italic">« {m.transcription} »</Text>}
              {m.texte && <Text size="sm" style={{ whiteSpace: 'pre-wrap' }}>{m.texte}</Text>}
              {m.resume && m.sens === 'entrant' && (
                <Text size="xs" c="dimmed" mt={2}>{m.categorie} · {m.resume}</Text>
              )}
            </Paper>
          </Box>
        )
      })}
      {apercu && !MANUELS.includes(apercu.canal) && (
        <Box style={{ alignSelf: 'flex-end', maxWidth: '85%' }}>
          <Paper p="xs" radius="md" style={{ border: '1px dashed var(--mantine-color-teal-6)' }}>
            <Text size="xs" c="dimmed" mb={2}>Brouillon · {LIBELLE_CANAL[apercu.canal]}</Text>
            {apercu.texte.split(/\n---\n/).map((b, i) => (
              <Text key={i} size="sm" style={{ whiteSpace: 'pre-wrap' }} mt={i ? 6 : 0}>{b}</Text>
            ))}
          </Paper>
        </Box>
      )}
    </Stack>
  )
}

// -- fiche du compte ------------------------------------------------------------------------------
export function FicheCompte({ fiche }: { fiche: Fiche | null }) {
  if (!fiche) return <Text size="sm" c="dimmed">Expéditeur rattaché à aucun compte.</Text>
  return (
    <Stack gap="xs">
      <div>
        <Title order={4}>{fiche.nom_court}</Title>
        <Text size="xs" c="dimmed">{fiche.nom}</Text>
      </div>
      <Group gap={6}>
        <Badge variant="light">{fiche.etape_libelle || fiche.etape}</Badge>
        {fiche.priorite && <Badge variant="outline" color="gray">{fiche.priorite}</Badge>}
        {fiche.interet != null && (
          <Group gap={0}>{Array.from({ length: 5 }, (_, i) => (
            <Star key={i} size={12} fill={i < (fiche.interet || 0) ? 'currentColor' : 'none'} />))}</Group>
        )}
        {fiche.commune && <Text size="xs" c="dimmed">{fiche.commune}</Text>}
      </Group>
      {fiche.contacts.length > 0 && (
        <Stack gap={2}>
          {fiche.contacts.map((c) => (
            <Text key={c.id} size="xs">
              <b>{[c.prenom, c.nom].filter(Boolean).join(' ') || c.id}</b>
              {c.poste || c.fonction ? ` · ${c.poste || c.fonction}` : ''}
              {c.whatsapp || c.tel ? ` · ${c.whatsapp || c.tel}` : ''}{c.email ? ` · ${c.email}` : ''}
            </Text>
          ))}
        </Stack>
      )}
      {fiche.taches.length > 0 && (
        <Paper withBorder p={6} radius="sm">
          <Text size="xs" fw={700} mb={2}>Tâches ouvertes</Text>
          {fiche.taches.map((t, i) => (
            <Text key={i} size="xs">
              {t.attente ? <Hourglass size={11} /> : <Clock size={11} />} {t.date.slice(8, 10)}/{t.date.slice(5, 7)}
              {t.heure ? ` ${t.heure}` : ''} · {t.texte}
            </Text>
          ))}
        </Paper>
      )}
      {fiche.contexte && <Box fz="xs"><MarkdownView source={fiche.contexte} /></Box>}
      <Divider label="Journal" labelPosition="left" />
      <Timeline bulletSize={10} lineWidth={1}>
        {fiche.journal.map((j, i) => (
          <Timeline.Item key={i} title={<Text size="xs" fw={600}>{j.date.slice(8, 10)}/{j.date.slice(5, 7)} · {j.type}</Text>}>
            <Text size="xs">{j.texte}</Text>
          </Timeline.Item>
        ))}
      </Timeline>
    </Stack>
  )
}

// -- signaler une erreur de l'agent ---------------------------------------------------------------
export function SignalerErreur({ cible, id, label, onFait }: {
  cible: 'brouillon' | 'message' | 'travail'; id: string | number; label?: string; onFait?: () => void
}) {
  const [ouvert, setOuvert] = useState(false)
  const [cat, setCat] = useState('ton')
  const [texte, setTexte] = useState('')
  const [maintenant, setMaintenant] = useState(false)
  async function envoyer() {
    try {
      await kn.retour(cible, id, cat, texte, maintenant)
      notifications.show({
        message: (cible === 'brouillon' ? "Erreur signalée : l’agent refait ce brouillon. " : 'Erreur signalée. ')
          + (maintenant ? 'Règle corrigée tout de suite.' : 'Règle corrigée ce soir.'),
      })
      setOuvert(false); setTexte(''); onFait?.()
    } catch (e) { erreur(e) }
  }
  return (
    <Popover opened={ouvert} onChange={setOuvert} width={340} position="bottom-end" withArrow shadow="md">
      <Popover.Target>
        <Tooltip label="Signaler une erreur de l’agent">
          {label
            ? <Button size="xs" variant="subtle" color="red" leftSection={<Flag size={14} />} onClick={() => setOuvert((o) => !o)}>{label}</Button>
            : <ActionIcon variant="subtle" color="red" onClick={() => setOuvert((o) => !o)}><Flag size={16} /></ActionIcon>}
        </Tooltip>
      </Popover.Target>
      <Popover.Dropdown>
        <Stack gap="xs">
          <Chip.Group value={cat} onChange={(v) => setCat(v as string)}>
            <Group gap={4}>{CATEGORIES_ERREUR.map((c) => <Chip key={c.value} value={c.value} size="xs">{c.label}</Chip>)}</Group>
          </Chip.Group>
          <TextInput size="xs" placeholder="En une phrase : ce qu’il aurait fallu faire" value={texte} autoFocus
            onChange={(e) => setTexte(e.currentTarget.value)} onKeyDown={(e) => { if (e.key === 'Enter') envoyer() }} />
          <Group justify="space-between">
            <Checkbox size="xs" label="Corriger maintenant" checked={maintenant} onChange={(e) => setMaintenant(e.currentTarget.checked)} />
            <Button size="xs" color="red" onClick={envoyer}>Signaler</Button>
          </Group>
        </Stack>
      </Popover.Dropdown>
    </Popover>
  )
}

// -- éditeur de brouillon -------------------------------------------------------------------------
const CANAUX_EDITABLES: { value: Canal; label: string }[] = ['whatsapp', 'vocal', 'email', 'sms', 'appel', 'courrier', 'visite']
  .map((c) => ({ value: c as Canal, label: LIBELLE_CANAL[c] }))

export function EditeurBrouillon({ b, onFini }: { b: Brouillon; onFini: () => void }) {
  const [f, setF] = useState<Brouillon>(b)
  const [quand, setQuand] = useState<'auto' | 'date'>('auto')
  const [date, setDate] = useState(versChamp(b.envoi_effectif || b.envoi_prevu))
  const [motif, setMotif] = useState('')
  const [demande, setDemande] = useState('')
  const [occupe, setOccupe] = useState(false)
  useEffect(() => { setF(b); setQuand('auto'); setDate(versChamp(b.envoi_effectif || b.envoi_prevu)) }, [b])
  const manuel = MANUELS.includes(f.canal)
  const modifs = useMemo(() => {
    const m: Partial<Brouillon> = {}
    for (const k of ['texte', 'canal', 'destinataire', 'objet', 'creneau_debut', 'creneau_fin', 'annuler_si_reponse', 'suite'] as const) {
      if (JSON.stringify(f[k]) !== JSON.stringify(b[k])) (m as Record<string, unknown>)[k] = f[k]
    }
    return m
  }, [f, b])
  const set = <K extends keyof Brouillon>(k: K, v: Brouillon[K]) => setF((x) => ({ ...x, [k]: v }))

  async function action(fn: () => Promise<unknown>, msg: string) {
    setOccupe(true)
    try { await fn(); notifications.show({ message: msg }); onFini() } catch (e) { erreur(e) } finally { setOccupe(false) }
  }
  const valider = () => action(async () => {
    const r = await kn.valider(f.id, modifs, quand === 'date' ? depuisChamp(date) : null)
    if (r.statut === 'en-relecture') notifications.show({ color: 'violet', message: "Message modifié : l’agent le relit avant l’envoi (1 à 2 min)" })
  }, manuel ? 'Validé (tâche et agenda, ou relecture si modifié)' : 'Validé')
  const enregistrer = () => action(() => kn.modifier(f.id, modifs), 'Enregistré')
  const refuser = () => action(() => kn.refuser(f.id, motif), 'Refusé')
  const reviser = () => {
    if (!demande.trim()) return
    action(() => kn.reviser(f.id, demande), "L’agent refait ce brouillon : la nouvelle version arrive dans « À valider » (1 à 2 min)")
      .then(() => setDemande(''))
  }

  const bulles = f.canal === 'whatsapp' ? f.texte.split(/\n---\n/).length : 1
  return (
    <Stack gap="xs" onKeyDown={(e) => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); valider() } }}>
      {f.enjeu && <Alert p={6} color="gray" variant="light"><Text size="xs"><b>Enjeu</b> · {f.enjeu}</Text></Alert>}
      {f.statut === 'echec' && <Alert p={6} color="red" variant="light"><Text size="xs">Échec : {f.erreur}</Text></Alert>}
      {f.statut === 'a-revoir' && <Alert p={6} color="yellow" variant="light"><Text size="xs">{f.note || 'À revoir'}</Text></Alert>}
      {f.statut === 'en-relecture' && (
        <Alert p={6} color="violet" variant="light"><Text size="xs">Vous avez modifié ce message : l’agent le relit et ajuste
          ce qui en dépend (appel, relance, tâches). Il partira ensuite tout seul, ou reviendra ici s’il y a une erreur.</Text></Alert>
      )}
      {f.statut === 'a-revoir' && b.proposition && b.proposition !== f.texte && (
        <Alert p={6} color="yellow" variant="light">
          <Text size="xs" fw={600}>Correction proposée par l’agent</Text>
          <Text size="xs" style={{ whiteSpace: 'pre-wrap' }}>{b.proposition}</Text>
          <Button mt={4} size="compact-xs" variant="light" onClick={() => set('texte', b.proposition!)}>Utiliser ce texte</Button>
        </Alert>
      )}
      {f.statut === 'en-revision' && (
        <Alert p={6} color="violet" variant="light"><Text size="xs">L’agent refait ce brouillon d’après votre commentaire ;
          la nouvelle version le remplacera dans « À valider ».</Text></Alert>
      )}
      {f.statut === 'programme' && (
        <Alert p={6} color="teal" variant="light">
          <Group justify="space-between"><Text size="xs">Envoi programmé {heure(f.envoi_effectif)}</Text>
            <Button size="compact-xs" variant="subtle" leftSection={<Undo2 size={12} />}
              onClick={() => action(() => kn.deprogrammer(f.id), 'Déprogrammé')}>Déprogrammer</Button></Group>
        </Alert>
      )}
      <Group grow align="flex-end">
        <Select size="xs" label="Canal" data={CANAUX_EDITABLES} value={f.canal} allowDeselect={false}
          onChange={(v) => set('canal', (v || f.canal) as Canal)} />
        {!['courrier', 'visite'].includes(f.canal) && (
          <TextInput size="xs" label={f.canal === 'email' ? 'Adresse' : 'Numéro'} value={f.destinataire || ''}
            onChange={(e) => set('destinataire', e.currentTarget.value)} />
        )}
      </Group>
      {['email', 'appel', 'courrier', 'visite'].includes(f.canal) && (
        <TextInput size="xs" label={f.canal === 'email' ? 'Objet' : 'Titre'} value={f.objet || ''}
          onChange={(e) => set('objet', e.currentTarget.value)} />
      )}
      <Textarea autosize minRows={4} maxRows={18} value={f.texte} onChange={(e) => set('texte', e.currentTarget.value)}
        description={f.canal === 'whatsapp' ? `${count(bulles, 'bulle(s)')} · une ligne « --- » seule coupe en deux messages`
          : f.canal === 'sms' ? `${f.texte.length}/160 caractères` : f.canal === 'vocal' ? `≈ ${Math.round(f.texte.split(/\s+/).length / 2.6)} s à l’oral` : undefined} />
      {(['visite', 'appel'].includes(f.canal)) && (
        <Group grow>
          <TextInput size="xs" type="datetime-local" label="Début (heure d’Abidjan)" value={versChamp(f.creneau_debut)}
            onChange={(e) => set('creneau_debut', depuisChamp(e.currentTarget.value))} />
          <TextInput size="xs" type="datetime-local" label="Fin" value={versChamp(f.creneau_fin)}
            onChange={(e) => set('creneau_fin', depuisChamp(e.currentTarget.value))} />
        </Group>
      )}
      {f.raison && <Text size="xs" c="dimmed"><b>Pourquoi</b> · {f.raison}</Text>}
      {f.note && f.statut !== 'a-revoir' && <Text size="xs" c="orange"><b>À vérifier</b> · {f.note}</Text>}
      {(f.tache_faite || f.suite) && (
        <Text size="xs" c="dimmed">
          {f.tache_faite && <>À {manuel ? 'la validation' : 'l’envoi'}, coche « {f.tache_faite} ». </>}
          {f.suite && <>Si pas de réponse : {f.suite.texte} le {f.suite.date.slice(8, 10)}/{f.suite.date.slice(5, 7)}
            {' '}<Anchor size="xs" onClick={() => set('suite', null)}>retirer</Anchor></>}
        </Text>
      )}
      {!manuel && (
        <Paper withBorder p={6} radius="sm">
          <Radio.Group value={quand} onChange={(v) => setQuand(v as 'auto' | 'date')}>
            <Stack gap={4}>
              <Radio size="xs" value="auto" label={b.envoi_prevu
                ? `Proposé par l’agent : ${heure(b.envoi_prevu)}`
                : 'Dès que possible, avec un délai humain (quelques minutes, entre 7 h 30 et 19 h 30)'} />
              <Group gap={6} wrap="nowrap">
                <Radio size="xs" value="date" label="Le" />
                <TextInput size="xs" type="datetime-local" value={date} onChange={(e) => { setDate(e.currentTarget.value); setQuand('date') }} />
              </Group>
            </Stack>
          </Radio.Group>
          {!f.repond_a && (
            <Checkbox mt={6} size="xs" checked={!!f.annuler_si_reponse} label="Ne pas envoyer si l’établissement écrit d’ici là"
              onChange={(e) => set('annuler_si_reponse', e.currentTarget.checked ? 1 : 0)} />
          )}
        </Paper>
      )}
      {['a-valider', 'a-revoir', 'echec'].includes(f.statut) && (
        <Group gap={6} wrap="nowrap" align="flex-end">
          <TextInput size="xs" style={{ flex: 1 }} label="Demander à l’agent de le refaire"
            placeholder="Ex. : appelle plutôt la secrétaire pour fixer un RV ; ajoute le remerciement pour la visite"
            value={demande} onChange={(e) => setDemande(e.currentTarget.value)}
            onKeyDown={(e) => { if (e.key === 'Enter' && !e.metaKey && !e.ctrlKey) { e.preventDefault(); e.stopPropagation(); reviser() } }} />
          <Button size="xs" variant="light" color="violet" leftSection={<PenLine size={12} />} disabled={!demande.trim()}
            loading={occupe} onClick={reviser}>Refaire</Button>
        </Group>
      )}
      {['a-valider', 'a-revoir', 'echec', 'programme'].includes(f.statut) && (
        <Group justify="space-between">
          <Group gap="xs">
            <Tooltip label="⌘ + Entrée">
              <Button size="sm" loading={occupe} onClick={valider} color="teal">
                {manuel ? 'Valider et planifier' : f.statut === 'echec' ? 'Réessayer' : quand === 'date' ? 'Programmer' : 'Valider'}
              </Button>
            </Tooltip>
            {Object.keys(modifs).length > 0 && <Button size="sm" variant="default" onClick={enregistrer}>Enregistrer</Button>}
          </Group>
          <Group gap={4}>
            <Popover width={260} position="top-end" withArrow>
              <Popover.Target><Button size="sm" variant="subtle" color="gray">Refuser</Button></Popover.Target>
              <Popover.Dropdown>
                <Stack gap={6}>
                  <TextInput size="xs" placeholder="Pourquoi ? (facultatif, aide le correcteur)" value={motif}
                    onChange={(e) => setMotif(e.currentTarget.value)} onKeyDown={(e) => { if (e.key === 'Enter') refuser() }} />
                  <Button size="xs" color="gray" onClick={refuser}>Refuser ce brouillon</Button>
                </Stack>
              </Popover.Dropdown>
            </Popover>
            <SignalerErreur cible="brouillon" id={f.id} label="Erreur" onFait={onFini} />
          </Group>
        </Group>
      )}
    </Stack>
  )
}
