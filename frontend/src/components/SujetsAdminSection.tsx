// Paramètres admin → Pédagogie : interrupteur du nouvel assistant de création de sujets
// (décision 80) et état des moteurs d'IA en ligne de commande (décision 11).
import { Badge, Group, Stack, Switch, Table, Text } from '@mantine/core'
import { notifications } from '@mantine/notifications'
import { useEffect, useState } from 'react'
import { api } from '../api'
import SettingsSection from './SettingsSection'
import { plural } from '../utils/plural'

type Status = {
  engines: { engine: string; label: string; cli: string; model: string; installed: boolean; paused_until: string | null }[]
  git: boolean; pending_push: string[]; queue: { id: string; title: string; status: string }[]; weekly_cap: number
}

export default function SujetsAdminSection() {
  const [enabled, setEnabled] = useState(false)
  const [status, setStatus] = useState<Status | null>(null)
  useEffect(() => {
    api.get<{ enabled: boolean }>('/api/sujets/enabled').then((x) => setEnabled(x.enabled)).catch(() => {})
    api.get<Status>('/api/sujets/admin/status').then(setStatus).catch(() => {})
  }, [])
  async function toggle(v: boolean) {
    try {
      await api.put('/api/sujets/enabled', { enabled: v })
      setEnabled(v)
      notifications.show({ color: 'blue', message: v ? 'Nouvel assistant activé' : 'Ancien assistant rétabli' })
    } catch (e) { notifications.show({ color: 'red', message: (e as Error).message }) }
  }
  return (
    <SettingsSection title="Assistant de création de sujets"
      description="Nouvel assistant : sujets écrits par l’IA en ligne de commande, banque commune. Désactivé, l’ancien assistant reste en place."
      action={<Switch checked={enabled} onChange={(e) => toggle(e.currentTarget.checked)} aria-label="Nouvel assistant" />}>
      {status && <Stack gap="xs">
        <Table fz="sm">
          <Table.Thead><Table.Tr><Table.Th>Moteur</Table.Th><Table.Th>Ligne de commande</Table.Th><Table.Th>Modèle</Table.Th><Table.Th>État</Table.Th></Table.Tr></Table.Thead>
          <Table.Tbody>{status.engines.map((e) => (
            <Table.Tr key={e.engine}><Table.Td>{e.label}</Table.Td><Table.Td>{e.cli}</Table.Td><Table.Td>{e.model}</Table.Td>
              <Table.Td>{!e.installed ? <Badge color="gray">non installé</Badge>
                : e.paused_until ? <Badge color="orange">en pause jusqu’à {new Date(e.paused_until).toLocaleTimeString('fr-FR')}</Badge>
                : <Badge color="green">prêt</Badge>}</Table.Td></Table.Tr>
          ))}</Table.Tbody>
        </Table>
        <Group gap="lg">
          <Text size="sm">File : <b>{status.queue.length}</b> {plural(status.queue.length, 'sujet(s)')}</Text>
          <Text size="sm">Plafond : <b>{status.weekly_cap}</b> sujets écrits par professeur et par semaine</Text>
          <Text size="sm">Banque git : <b>{status.git ? `oui · ${status.pending_push.length} à pousser` : 'non (publiée au commit du centre)'}</b></Text>
        </Group>
      </Stack>}
    </SettingsSection>
  )
}
