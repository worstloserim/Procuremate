// POST /v1/chat/stream answers with Server-Sent Events: lines "data: {json}" and a blank line after each event.
// The network can cut the text anywhere, so we keep the unfinished part for the next piece.

/** Take every finished event out of the buffer. Returns the events and the unfinished rest. */
export function takeEvents(buffer) {
  const events = [];
  let rest = buffer;
  let cut;
  while ((cut = rest.indexOf("\n\n")) >= 0) {
    const block = rest.slice(0, cut);
    rest = rest.slice(cut + 2);
    const data = block
      .split("\n")
      .filter((line) => line.startsWith("data:"))
      .map((line) => line.slice(5).trimStart())
      .join("\n");
    if (!data) continue;
    try {
      events.push(JSON.parse(data));
    } catch {
      /* a broken event is skipped, the stream goes on */
    }
  }
  return { events, rest };
}

/** Read a streaming Response and call onEvent for each event, in order. */
export async function readStream(response, onEvent) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const { events, rest } = takeEvents(buffer);
    buffer = rest;
    events.forEach(onEvent);
  }
}
