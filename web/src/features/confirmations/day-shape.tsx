/**
 * Yesterday in one line: how much got done, how much went on its own and how much stopped for a
 * person, with the count on each strength beside it. It is the same day whatever the rows say, so
 * pointing at a strength below shows at once what a change would mean. A quiet day is one quiet line.
 */
import type { ConfirmDay } from '@/api/types';
import { Card } from '@/components/ui/card';
import { cn } from '@/lib/cn';
import type { DayShape, Rung } from '@/lib/confirm';
import { RUNG_WORDS, RUNGS } from '@/lib/confirm';
import { RungIcon } from './marks';

const things = (count: number) => (count === 1 ? '1 thing' : `${count} things`);

interface Props {
  day: Pick<ConfirmDay, 'label'>;
  shape: DayShape;
  /** What a change would do to a day like this one. */
  note: React.ReactNode;
  /** The rung being pointed at in the rows below. */
  lit: Rung | null;
}

export function DaySummary({ day, shape, note, lit }: Props) {
  if (shape.total === 0) {
    return <p className="text-secondary text-faint">Nothing stopped for a person {day.label.toLowerCase()}.</p>;
  }
  return (
    <Card role="region" aria-label={`The shape of ${day.label.toLowerCase()}`} className="grid gap-2 px-6 py-4">
      <p className="tabular text-label text-pretty text-fg">
        {day.label}: {things(shape.total)} got done. {shape.own} went on their own, and {shape.stopped} stopped for a person.
      </p>
      <dl className="flex flex-wrap gap-x-6 gap-y-2">
        {RUNGS.map((rung) => (
          <div key={rung} className={cn('flex items-center gap-2 text-secondary transition-opacity duration-(--duration-fast) ease-standard', lit && lit !== rung && 'opacity-60')}>
            <dt className="flex items-center gap-2 text-muted">
              <RungIcon rung={rung} className="size-4 shrink-0 text-faint" />
              {RUNG_WORDS[rung].word}
            </dt>
            <dd className="tabular text-fg">{shape.lanes[rung]}</dd>
          </div>
        ))}
      </dl>
      {/* Always there, so pointing at a step never moves the page under the pointer. */}
      <p aria-live="polite" className="min-h-5 text-secondary text-faint">
        {note}
      </p>
    </Card>
  );
}
