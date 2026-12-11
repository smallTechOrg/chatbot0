# Capability: Images and files (phase 3)

## What It Does
Keeps our own private copy of every image, voice note, video and document a customer sends, shows them in the
thread, and lets staff send images and documents.

## Inputs
| Input | Type | Source | Required |
|---|---|---|---|
| Inbound media message | `image`, `audio`, `video`, `document`, `sticker` with Meta media id, mime, filename, caption | webhook | — |
| Outbound file + caption | multipart upload (api.md limits) | composer | for a send |

## Outputs
| Output | Type | Destination |
|---|---|---|
| Stored file | object `media/<tenant_id or 0>/<conversation_id>/<message_id>/<safe filename>` | private bucket (per environment) or `CHATBOT0_MEDIA_LOCAL_DIR` |
| Media columns on the message (data.md, phase 3) | row | Postgres |
| Image/document message | WhatsApp message | customer |

## External Calls
| System | Operation | On Failure |
|---|---|---|
| Graph API | `GET /{media_id}` (url, mime, size), `GET <url>` with the token (bytes) | `media_status = failed`; retried on the next view |
| Graph API | `POST /{phone_number_id}/media` (upload), then `POST .../messages` type `image`/`document` with the id | message `failed` with Meta's error |
| Cloud Storage | upload (streamed), download (streamed) | inbound: `failed`, retried on view; outbound: 502 before anything is sent |

## Business Rules
- Download happens in the webhook request right after the message is recorded (`media_status = pending`), streamed
  to storage in 1 MiB chunks, `CHATBOT0_WHATSAPP_TIMEOUT` per Graph call; larger than `CHATBOT0_MEDIA_MAX_BYTES` -> `too_large`
  (not stored, shown as "File too large to keep").
- `GET /api/inbox/media/<id>` streams from storage; when the file is not stored yet it tries Meta once more (media
  ids stay retrievable for a limited time) and stores it.
- Bot mode still answers media with the existing text-only reply; human mode never auto-replies.
- In both modes the customer's file is noted in the bot's memory as a customer message: `[Customer sent a photo] <caption>`,
  `[Customer sent a document: name.pdf] <caption>` (also audio, video, sticker, location, contact). The text-only reply
  itself is not saved. A failed write is logged and never stops the flow.
- Outbound: stored first, then uploaded to Meta, then sent; takes over like any human send; 24-hour window applies.
- File names are sanitized (`[^A-Za-z0-9._-]` -> `_`, max 100 chars); the bucket is private; files are only reachable
  through the authenticated endpoint, with the same tenant rule as the thread.
- `CHATBOT0_MEDIA_BUCKET` unset: the local folder backend (dev/tests). Deployed environments get `CHATBOT0_MEDIA_BUCKET` from
  `deploy.yml`; the buckets come from the infra PR (architecture.md, "Infrastructure").

## Success Criteria
- [ ] A webhook image (fake Graph serving 48 KiB of JPEG bytes) produces a message `kind = image`, `media_status =
      stored`, and `GET /api/inbox/media/<id>` returns the identical bytes with `Content-Type: image/jpeg`.
- [ ] A user of another tenant gets 404 from the media endpoint.
- [ ] Fake Graph failing the download leaves `media_status = failed`; the next `GET` (Graph now working) returns
      200 and sets `stored`.
- [ ] A 20 MiB upload is refused with 413/400 before any Graph call; a `.exe` is refused with 400.
- [ ] Uploading a PDF sends a `document` message whose fake Graph payload carries the uploaded media id and the
      file name; the thread shows the document chip and status.
- [ ] With `CHATBOT0_MEDIA_BUCKET` set to a test bucket name and the storage client stubbed, objects are written under
      `media/<tenant>/<conversation>/<message>/`.
- [ ] Browser smoke: an inbound image renders as an `<img>` whose request returns 200; attaching a PDF and sending
      shows "Accepted by WhatsApp, not delivered yet".
