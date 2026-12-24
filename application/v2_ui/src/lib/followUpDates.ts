// followUpDates.ts
// Due dates are calendar days ("2027-01-09"), not moments. Read as a moment they would show the
// day before to anyone west of Greenwich, so they are always built from their parts.

function calendarDay(value: string): Date | null {
    const parts = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
    return parts ? new Date(Number(parts[1]), Number(parts[2]) - 1, Number(parts[3])) : null;
}

/** "9 Jan", with the year when it isn't this one, in the reader's own format. */
export function workspaceDateLabel(value: string, today = new Date()): string {
    const day = calendarDay(value);
    if (!day) return value;
    return day.toLocaleDateString(undefined, {
        day: 'numeric', month: 'short', ...(day.getFullYear() === today.getFullYear() ? {} : { year: 'numeric' }),
    });
}

/** A follow-up due today is not late yet. */
export function isPastDue(value: string | null, today = new Date()): boolean {
    const day = value ? calendarDay(value) : null;
    return day !== null && day < new Date(today.getFullYear(), today.getMonth(), today.getDate());
}
