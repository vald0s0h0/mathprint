// Bloc « Guides pour les élèves en difficulté » de l'ancien assistant, repris tel quel
// (décision 51) : interrupteur, « Donner les guides à tous », curseur gradué et dix
// barres par niveau avec l'effectif de chaque niveau. Même formule que le serveur
// (guideCurve.ts, miroir de student_history.guide_ratio).
import { Badge, Box, Card, Checkbox, Collapse, Group, Slider, Stack, Switch, Text, ThemeIcon } from '@mantine/core'
import { Lightbulb } from 'lucide-react'
import { guideRatio } from '../subjects/guideCurve'

export type LevelCount = { level: number; count: number }

function GuideGradient({ reach, levels }: { reach: number; levels: LevelCount[] }) {
  const byLevel = new Map(levels.map((l) => [l.level, l.count]))
  return (
    <Group gap={6} align="flex-end" wrap="nowrap" style={{ height: 150 }}>
      {Array.from({ length: 10 }, (_, i) => i + 1).map((lvl) => {
        const r = guideRatio(lvl, reach)
        const n = byLevel.get(lvl) ?? 0
        return (
          <Stack key={lvl} gap={2} align="center" style={{ flex: 1, minWidth: 0 }}>
            <Text fz={10} c="dimmed">{Math.round(r * 100)}%</Text>
            <Box style={{
              width: '100%', height: 90, display: 'flex', alignItems: 'flex-end',
              background: 'var(--mantine-color-default-hover)', borderRadius: 4,
            }}>
              <Box style={{
                width: '100%', height: `${Math.max(2, r * 100)}%`, borderRadius: 4,
                background: 'var(--mantine-color-yellow-filled)', transition: 'height 150ms',
              }} />
            </Box>
            <Text fz={11} fw={500}>{lvl}</Text>
            <Text fz={10} c={n ? undefined : 'dimmed'}>{n ? `${n} él.` : '—'}</Text>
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
    <Card withBorder padding="md">
      <Stack gap="sm">
        <Group justify="space-between" wrap="nowrap" align="flex-start">
          <Group gap="sm" wrap="nowrap" align="flex-start">
            <ThemeIcon variant="light" color="yellow" size={34}><Lightbulb size={18} /></ThemeIcon>
            <div>
              <Text fw={600} size="sm">Inclure les guides pour les élèves en difficulté</Text>
              <Text size="xs" c="dimmed">
                Encadrés d'aide (fond jaune) imprimés progressivement selon le niveau de chaque
                élève : plus il est en difficulté, plus ses exercices sont guidés. Un même guide
                n'est imprimé qu'une fois par copie. Un élève très guidé peut recevoir un ou deux
                exercices de moins.
              </Text>
            </div>
          </Group>
          <Switch size="md" color="yellow" checked={on} aria-label="Inclure les guides"
            onChange={(e) => onChange({ guides: e.currentTarget.checked })} />
        </Group>
        <Collapse in={on}>
          <Checkbox color="yellow" mt="xs" checked={all}
            onChange={(e) => onChange({ guides_all: e.currentTarget.checked })}
            label="Donner les guides à tous les élèves"
            description="Tous les encadrés d'aide sont imprimés sur toutes les copies, quel que soit le niveau." />
          <Collapse in={!all}>
            <Group gap="md" align="center" wrap="nowrap" mt="md">
              <Text size="sm" w={150} style={{ flexShrink: 0 }}>Jusqu'à quel niveau aider</Text>
              <Slider style={{ flex: 1 }} color="yellow" value={reach}
                onChange={(v) => onChange({ reach: v })} step={5} min={0} max={100}
                label={(v) => `${v} %`}
                marks={[0, 25, 50, 75, 100].map((value) => ({ value, label: `${value} %` }))} />
              <Badge size="lg" variant="light" color="yellow" w={70}>{reach} %</Badge>
            </Group>
            <Box mt="lg">
              <GuideGradient reach={reach} levels={levels} />
              <Text size="xs" c="dimmed" ta="center" mt={4}>
                Part d'exercices guidés par niveau (1 → 10), et nombre d'élèves des classes choisies à ce niveau
              </Text>
            </Box>
          </Collapse>
        </Collapse>
      </Stack>
    </Card>
  )
}
