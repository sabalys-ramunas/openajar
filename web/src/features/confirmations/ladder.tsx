/**
 * How strong a yes each thing needs, one thing per line: what it is on the left, and on the right the
 * four strengths by name, the chosen one lifted out of the well. Each strength is a radio, so a click
 * or the arrow keys move it. A strength a row may not take is drawn with a lock and says why on hover:
 * seeing the floor is half of trusting it.
 */
import { RadioGroup } from 'radix-ui';
import { AlertTriangle, Lock } from 'lucide-react';
import type { ConfirmRow } from '@/api/types';
import { Tooltip } from '@/components/ui/menu';
import { cn } from '@/lib/cn';
import type { Rung, Rungs } from '@/lib/confirm';
import { offers, RUNG_WORDS, RUNGS, rungLine, ROWS } from '@/lib/confirm';
import { RungIcon } from './marks';

const SEGMENT = 'inline-flex h-8 min-w-0 items-center justify-center gap-2 rounded-md border border-transparent px-3 text-secondary whitespace-nowrap';

interface PickerProps {
  /** "Money", or "Money, Meridian Travel": the picker's name for a screen reader. */
  label: string;
  row: ConfirmRow;
  rung: Rung;
  /** The lowest step this row may take here. */
  floor: Rung;
  chat: boolean;
  /** Why it can go no lower, for the lock. */
  because?: string;
  /** Points at a step before choosing it, so the day above can show what it would mean. */
  onPeek?: (rung: Rung | null) => void;
  onPick?: (rung: Rung) => void;
}

/** The strength as a fact, for someone who may not change it. */
function RungPill({ rung, label }: { rung: Rung; label: string }) {
  return (
    <span aria-label={`${label}: ${RUNG_WORDS[rung].word}`} className={cn(SEGMENT, 'justify-self-start border-line bg-inset text-fg')}>
      <RungIcon rung={rung} className="size-4 shrink-0 text-faint" />
      {RUNG_WORDS[rung].word}
    </span>
  );
}

export function RungPicker({ label, row, rung, floor, chat, because, onPeek, onPick }: PickerProps) {
  if (!onPick) return <RungPill rung={rung} label={label} />;
  const lockedWhy = (step: Rung) => (step === 'chat' && row === 'after_untrusted' ? 'A yes in chat never counts after outside words.' : (because ?? `It can go no lower than ${RUNG_WORDS[floor].word.toLowerCase()} here.`));
  return (
    <RadioGroup.Root
      aria-label={`How strong a yes: ${label}`}
      value={rung}
      onValueChange={(next) => onPick(next as Rung)}
      onPointerLeave={() => onPeek?.(null)}
      onBlur={() => onPeek?.(null)}
      orientation="horizontal"
      className="grid w-full grid-cols-2 gap-1 rounded-lg border border-line bg-inset p-1 sm:w-fit sm:grid-cols-4 sm:justify-self-start"
    >
      {RUNGS.map((step) => {
        if (!offers(row, step, floor)) {
          return (
            <Tooltip key={step} label={lockedWhy(step)}>
              <span aria-hidden="true" className={cn(SEGMENT, 'cursor-not-allowed text-disabled')}>
                <Lock className="size-3 shrink-0" />
                {RUNG_WORDS[step].word}
              </span>
            </Tooltip>
          );
        }
        return (
          <Tooltip key={step} label={rungLine(step, chat)}>
            <RadioGroup.Item
              value={step}
              aria-label={RUNG_WORDS[step].word}
              onPointerEnter={(event) => event.pointerType === 'mouse' && onPeek?.(step)}
              onFocus={() => onPeek?.(step)}
              className={cn(
                SEGMENT,
                'text-muted transition-colors duration-(--duration-fast) ease-standard hover:text-fg',
                // aria-checked, not data-state: the tooltip around it writes its own data-state
                'aria-checked:border-line aria-checked:bg-card aria-checked:text-fg aria-checked:shadow-lift',
              )}
            >
              <RungIcon rung={step} className="size-4 shrink-0 text-faint" />
              {RUNG_WORDS[step].word}
            </RadioGroup.Item>
          </Tooltip>
        );
      })}
    </RadioGroup.Root>
  );
}

export interface YesScope {
  id: string | null;
  name: string;
  rungs: Rungs;
  floors: Record<ConfirmRow, Rung>;
}

interface RowsProps {
  scope: YesScope;
  chat: boolean;
  /** Who may change which row. Without it, the row is drawn and cannot be changed. */
  may: (row: ConfirmRow) => boolean;
  /** What the row did yesterday, or null when there is nothing worth saying. */
  seen: (row: ConfirmRow) => string | null;
  onPeek: (row: ConfirmRow, rung: Rung | null) => void;
  onPick: (row: ConfirmRow, rung: Rung) => void;
}

/** Every thing that can stop for a person, each with its strength, then looking, which never does. */
export function YesRows({ scope, chat, may, seen, onPeek, onPick }: RowsProps) {
  return (
    <ul aria-label={`How strong a yes each thing needs, ${scope.name.toLowerCase()}`} className="divide-y divide-line">
      {ROWS.map((row) => {
        const rung = scope.rungs[row.key];
        const label = scope.id ? `${row.title}, ${scope.name}` : row.title;
        const note = seen(row.key);
        const warn = rung === 'auto' && row.whenAuto;
        return (
          <li key={row.key} className="grid gap-3 px-6 py-4">
            <div className="min-w-0">
              <p className="text-label text-fg">{row.title}</p>
              <p className="mt-1 text-secondary text-pretty text-muted">
                {row.covers}
                {row.because ? <span className="sr-only"> {row.because}</span> : null}
              </p>
              {warn ? (
                <p role="note" className="mt-2 flex items-start gap-2 text-secondary text-pretty text-warn">
                  <AlertTriangle aria-hidden="true" className="mt-1 size-4 shrink-0" />
                  {row.whenAuto}
                </p>
              ) : null}
              {note ? <p className="mt-1 text-caption text-faint">{note}</p> : null}
            </div>
            <RungPicker
              label={label}
              row={row.key}
              rung={rung}
              floor={scope.floors[row.key]}
              chat={chat}
              because={row.because}
              onPeek={may(row.key) ? (next) => onPeek(row.key, next) : undefined}
              onPick={may(row.key) ? (next) => onPick(row.key, next) : undefined}
            />
          </li>
        );
      })}
      <li className="flex flex-wrap items-center gap-3 px-6 py-4">
        <div className="min-w-0 flex-1">
          <p className="text-label text-fg">Looking and drafting</p>
          <p className="mt-1 text-secondary text-muted">Nothing leaves, so nothing asks.</p>
        </div>
        <RungPill rung="auto" label="Looking and drafting" />
      </li>
    </ul>
  );
}
