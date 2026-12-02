# Image Edit Transparency and Fidelity Fix

**Version:** 0.261.532

## Issue

1. Asking the image editor's **Ask AI** to "make the background transparent" returned an image with a
   painted grey-and-white checkerboard, not real transparency. Choosing **Transparent** under
   **Controls** worked.
2. Editing an uploaded image (for example "remove the text") produced a loose re-creation of the
   picture instead of the same picture with the requested change.

## Root Cause

- Transparency is an image API rendering option (`background: transparent`), not something the
  model can produce from prompt text. Controls send that option. Ask AI sent only the instruction
  text, so the model drew what transparency looks like in an editor. Image mode in chat had the
  same gap ("a logo with a transparent background").
- An edit with a single uploaded reference image was sent with the prompt "Use the attached
  reference image as the visual basis." That wording asks for a new image based on the reference,
  which lets the model redraw everything.
- Editor edits (Ask AI on a generated image) never passed `input_fidelity`, even for models that
  support it. Image-mode reference edits already did.

## Technical Details

### Files Modified

- `application/single_app/functions_image_instruction_options.py` (new): reads the rendering
  options an instruction asks for. A chat model (the configured GPT deployment, the same client as
  the diagram editor's assist) returns one value per option the selected image model offers,
  using a strict JSON schema whose enums are that model's own `sizes`, `qualities` and
  `backgrounds`. Replies are checked against the capability again. Options set explicitly by the
  request always win. No call is made when the model offers no options. A failed call is logged
  and the edit proceeds without options.
- `functions_image_edit.py`: Ask AI (`origin == 'ai'`) reads rendering options from the
  instruction. Source edits pass `input_fidelity='high'` when the model supports it.
  `request_image_edit` accepts and forwards `input_fidelity`.
- `route_backend_chats.py`: Image-mode generation, with or without reference images, reads
  rendering options from the user's message and passes them to the image request.
- `functions_image_references.py`: a single reference image is framed as an edit ("Edit the
  attached image as follows: ... Keep every part of the image that this does not change ...").
  Multiple references keep the numbered framing.

### Not Changed

- The chat planner's `generate_image` step already offers `background` as an enum of the model's
  values. Its tool description was left as is.

## Limitations

- GPT image models regenerate the whole image even for an edit. High input fidelity and edit
  wording keep it much closer, but the result is not a pixel-for-pixel copy. For a small change
  such as removing a caption, paint a region in the editor: a mask limits the change to that area.
- Each Ask AI edit and Image-mode request now makes one small chat-model call before the image
  call, only when the image model offers rendering options.

## Validation

- `functional_tests/test_image_instruction_rendering_options.py`: transparent background read
  from an instruction, out-of-range values dropped, explicit options winning, no call without
  options, failed and malformed replies, and the editor and Image-mode wiring.
- Updated wording assertions in `test_image_reference_resolver.py`,
  `test_chat_image_reference_request.py`, `test_orchestration_image_references.py` and
  `test_image_chat_route_integration.py`.
