// ChatLinksControlCenterLink.tsx
// Where chat links are managed once the administrator turns them on.
//
// Global links are created, and every link is reviewed and revoked, in Control Center's
// Chat Links section. This points there rather than keeping a second copy of that list.
// It opens in a new tab, so leaving for Control Center never drops settings that have not
// been saved yet.

import { ExternalLink } from 'lucide-react';
import { Link } from 'react-router-dom';

export function ChatLinksControlCenterLink({ help }: { help?: string }) {
    return (
        <div className="py-3">
            {help ? <p className="mb-2 text-xs leading-relaxed text-text-3">{help}</p> : null}
            <Link
                to="/control-center/chat-links"
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1.5 text-sm font-medium text-accent hover:underline"
            >
                Open Chat Links in Control Center
                <span className="sr-only"> (opens in a new tab)</span>
                <ExternalLink size={13} aria-hidden="true" />
            </Link>
        </div>
    );
}
