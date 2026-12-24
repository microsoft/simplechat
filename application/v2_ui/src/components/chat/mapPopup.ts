// mapPopup.ts
// The details popup for a marker, path or area on a map, shared by inline maps and the shared map panel.
//
// Every label, description and field is action output, so the popup is built with DOM calls and
// filled with `textContent`: React never owns it and nothing in it is read as markup. A photo loads
// only from the https link the map reader accepted.

import type { MapField, MapImage } from '../../lib/inlineMaps';

/** What the popup and the list show for one marker, path or area. */
export interface FeatureDetails {
    /** The feature's ID on a shared map, so a question can be about it. */
    featureId?: string;
    label: string;
    description: string;
    image: MapImage | null;
    fields: MapField[];
    /** A marker's own position, so its popup stays put while the pointer moves over the marker. */
    anchor?: number[];
}

/** A marker's photo opened full size, named by its caption or else by the marker's label. */
export interface OpenedImage {
    url: string;
    title: string;
}

export type OpenImage = (image: OpenedImage) => void;

export function openedImage(image: MapImage, label: string): OpenedImage {
    return { url: image.url, title: image.caption || label };
}

/** A clickable photo and its caption, for the popup. */
function createPhoto(image: MapImage, label: string, onOpenImage: OpenImage): HTMLElement[] {
    const opened = openedImage(image, label);
    const button = document.createElement('button');
    button.type = 'button';
    button.title = 'View the full-size photo';
    button.setAttribute('aria-label', `View the full-size photo: ${opened.title}`);
    button.setAttribute('aria-haspopup', 'dialog');
    button.className = 'mb-1.5 block w-full cursor-zoom-in overflow-hidden rounded-md bg-black';
    const photo = document.createElement('img');
    photo.alt = opened.title;
    photo.referrerPolicy = 'no-referrer';
    photo.decoding = 'async';
    // A fixed height, so the popup has its final size before the photo arrives.
    photo.className = 'block h-36 w-full object-contain';
    photo.addEventListener('error', () => {
        const note = document.createElement('div');
        note.className = 'mb-1.5 italic text-text-3';
        note.textContent = 'The photo could not be loaded.';
        button.replaceWith(note);
    });
    photo.src = image.url;
    button.append(photo);
    button.addEventListener('click', () => onOpenImage(opened));
    if (!image.caption) {
        return [button];
    }
    const caption = document.createElement('div');
    caption.className = '-mt-0.5 mb-1.5 text-[11px] text-text-3';
    caption.textContent = image.caption;
    return [button, caption];
}

/**
 * The popup shown for a hovered or clicked marker, path or area. Built here so React never owns it.
 *
 * `askAbout` answers what to do when the reader asks AI about the feature on show, or null while that isn't
 * offered. It is read each time the popup opens, because it can change after the map was drawn.
 */
export function createPopup(onOpenImage: OpenImage, askAbout?: () => ((details: FeatureDetails) => void) | null) {
    const element = document.createElement('div');
    element.className =
        'hidden max-w-[16rem] rounded-lg border border-edge bg-surface-solid px-2.5 py-1.5 text-xs text-text-1 shadow-lift';
    const media = document.createElement('div');
    const title = document.createElement('div');
    title.className = 'font-medium';
    const description = document.createElement('div');
    description.className = 'mt-0.5 text-text-2';
    const fieldList = document.createElement('dl');
    fieldList.className = 'mt-1 grid grid-cols-[auto_minmax(0,1fr)] gap-x-2 gap-y-0.5';
    const ask = document.createElement('button');
    ask.type = 'button';
    ask.textContent = 'Ask AI about this';
    ask.className = 'mt-1.5 hidden rounded-md bg-accent-soft px-2 py-1 text-[11px] font-medium text-accent hover:underline';
    element.append(media, title, description, fieldList, ask);
    let shown: FeatureDetails | null = null;
    ask.addEventListener('click', () => {
        if (shown) askAbout?.()?.(shown);
    });

    return {
        element,
        show(details: FeatureDetails) {
            element.classList.remove('hidden');
            ask.classList.toggle('hidden', !details.featureId || !askAbout?.());
            if (details === shown) {
                return;
            }
            shown = details;
            element.classList.toggle('w-72', Boolean(details.image));
            element.classList.toggle('max-w-[16rem]', !details.image);
            media.replaceChildren(...(details.image ? createPhoto(details.image, details.label, onOpenImage) : []));
            title.textContent = details.label;
            description.textContent = details.description;
            description.classList.toggle('hidden', !description.textContent);
            fieldList.replaceChildren(...details.fields.flatMap((field) => {
                const term = document.createElement('dt');
                term.className = 'text-text-3';
                term.textContent = field.label;
                const value = document.createElement('dd');
                value.className = 'min-w-0 break-words';
                value.textContent = field.value;
                return [term, value];
            }));
            fieldList.classList.toggle('hidden', details.fields.length === 0);
        },
        hide() {
            element.classList.add('hidden');
        },
    };
}
