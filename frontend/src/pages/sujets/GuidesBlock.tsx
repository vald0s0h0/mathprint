// Bloc « Guides pour les élèves en difficulté » de l'ancien assistant (décision 51) :
// interrupteur, « Donner les guides à tous », curseur gradué et dix barres par niveau
// avec l'effectif de chaque niveau. Même formule que le serveur (guideCurve.ts, miroir
// de student_history.guide_ratio). Disposé en largeur pour que l'écran des réglages
// tienne sans défiler : réglages à gauche, barres à droite.
import { Badge, Box, Card, Checkbox, Group, Slider, Stack, Switch, Text, ThemeIcon } from '@mantine/core'
import { Lightbulb } from 'lucide-react'
import { guideRatio } from '../subjects/guideCurve'

export type LevelCount = { level: number; count: number }

function GuideGradient({ reach, all, levels }: { reach: number; all: boolean; levels: LevelCount[] }) {
  const byLevel = new Map(levels.map((l) => [l.level, l.count]))
  return (
    <Group gap={5} align="flex-end" wrap="nowrap" style={{ flex: 1, minWidth: 0 }}>
      {Array.from({ length: 10 }, (_, i) => i + 1).map((lvl) => {
        const r = all ? 1 : guideRatio(lvl, reach)
        const n = byLevel.get(lvl) ?? 0
        return (
          <Stack key={lvl} gap={1} align="center" style={{ flex: 1, minWidth: 0 }}>
            <Text fz={10} c="dimmed">{Math.round(r * 100)}%</Text>
            <Box style={{
              width: '100%', height: 54, display: 'flex', alignItems: 'flex-end',
              background: 'var(--mantine-color-default-hover)', borderRadius: 4,
            }}>
              <Box style={{
                width: '100%', height: `${Math.max(3, r * 100)}%`, borderRadius: 4,
                background: 'var(--mantine-color-yellow-filled)', transition: 'height 150ms',
              }} />
            </Box>
            <Text fz={11} fw={600} lh={1.2}>{lvl}</Text>
            <Text fz={10} lh={1.1} c={n ? undefined : 'dimmed'}>{n ? `${n} él.` : '—'}</Text>
          </Stack>
        )
      })}
    </Group>
  )
}

export default function GuidesBlock({ on, all, reach, levels, onChange }: {
  on: boolean; all: boolean; reach: number; levels: LevelCount[]
  onChange: (v: { guides?: boolean; guides_all?: boolean; reach?: number }) => void
}) {
  return (
    <Card withBorder padding="sm" radius="md">
      <Group align="stretch" wrap="nowrap" gap="lg">
        <Stack gap={8} style={{ flex: '0 1 46%', minWidth: 0 }}>
          <Group justify="space-between" wrap="nowrap" align="flex-start" gap="sm">
            <Group gap="sm" wrap="nowrap" align="flex-start">
              <ThemeIcon variant="light" color="yellow" size={30} radius="md"><Lightbulb size={16} /></ThemeIcon>
              <div>
                <Text fw={650} size="sm">Guides pour les élèves en difficulté</Text>
                <Text size="xs" c="dimmed" lh={1.35}>
                  Encadrés d’aide (fond jaune), plus nombreux pour les élèves les moins à l’aise.
                  Un même guide n’est imprimé qu’une fois par copie.
                </Text>
              </div>
            </Group>
            <Switch size="md" color="yellow" checked={on} aria-label="Inclure les guides"
              onChange={(e) => onChange({ guides: e.currentTarget.checked })} />
          </Group>
          {on && (
            <>
              <Checkbox size="xs" color="yellow" checked={all}
                onChange={(e) => onChange({ guides_all: e.currentTarget.checked })}
                label="Donner les guides à tous les élèves" />
              <Group gap="sm" align="center" wrap="nowrap" style={{ opacity: all ? 0.4 : 1 }}>
                <Text size="xs" style={{ flexShrink: 0 }}>Aider jusqu’à</Text>
                <Slider style={{ flex: 1 }} size="sm" color="yellow" value={reach} disabled={all}
                  onChange={(v) => onChange({ reach: v })} step={5} min={0} max={100}
                  label={(v) => `${v} %`} marks={[0, 25, 50, 75, 100].map((value) => ({ value }))} />
                <Badge variant="light" color="yellow" w={58}>{reach} %</Badge>
              </Group>
            </>
          )}
        </Stack>
        <Box style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', justifyContent: 'flex-end',
          opacity: on ? 1 : 0.35, borderLeft: '1px solid var(--mantine-color-default-border)', paddingLeft: 'var(--mantine-spacing-md)' }}>
          <GuideGradient reach={reach} all={all} levels={levels} />
          <Text fz={10} c="dimmed" ta="center" mt={2}>
            Part d’exercices guidés par niveau (1 → 10) · élèves des classes choisies à ce niveau
          </Text>
        </Box>
      </Group>
    </Card>
  )
}
