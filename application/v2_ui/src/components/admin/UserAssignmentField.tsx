// UserAssignmentField.tsx
// An admin setting that holds the users who may use something, edited as chips with their names.

import type { AdminField } from '../../lib/adminFields';
import { PrincipalListEditor } from './governance/PrincipalListEditor';

export function UserAssignmentField({
    field,
    value,
    error,
    disabled,
    onChange,
}: {
    field: AdminField;
    value: unknown;
    error?: string;
    disabled?: boolean;
    onChange: (next: string[]) => void;
}) {
    const ids = Array.isArray(value) ? value.map((id) => String(id)) : [];
    return (
        <div data-testid={`user-assignment-${field.key}`}>
            <PrincipalListEditor
                kind="users"
                title={field.label}
                tone="allow"
                ids={ids}
                onChange={onChange}
                emptyText="Nobody is assigned."
                idPrefix={`user-assignment-${field.key}`}
                disabled={disabled}
            />
            {field.help ? <p className="mt-1 text-xs text-text-3">{field.help}</p> : null}
            {error ? <p role="alert" className="mt-1 text-xs text-danger">{error}</p> : null}
        </div>
    );
}
