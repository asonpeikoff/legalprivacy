# Packet-layer design: shaping the noise where it travels

Status: prototype, experimental, **off by default**. This document is the design
record for the packet-shaping layer (module `legalprivacy/packetshaper.py`,
settings on the clearnet transport). It states what the layer does, what it
deliberately does not do, and what is still missing. Numbers are cited with
their source; where a number is unverified, that is said in the same sentence.

## 1. Why this exists

Every byte of noise traffic travels as packets. A packet-level observer — the
kind website-fingerprinting (WF) research studies — sees packet sizes, timing
and order, even when the traffic is encrypted. Until now legalPrivacy shaped
only the *request* layer: which sites, how often, in what order, with what
headers (`scheduler.py`, `pacing.py`, `humanize.py`). That leaves the packet
layer as whatever `requests`, Playwright and the operating system's TCP stack
happen to produce. The request layer is real defence against a request-log or
DNS-log observer; against a packet-level observer it is not a defence at all.
So packet shaping is required, not optional. The question is only *where* the
shaping happens.

## 2. Interception point: a local shaping proxy

The shaping happens in a small proxy that runs on this computer only
(`127.0.0.1`, a port the app picks when it starts). The plain clearnet lane
routes its visits through it; the proxy shapes the traffic passing through
and forwards it to the site (or to the proxy the user already configured, if
one is set). No kernel module, no TUN device, no administrator rights, no new
dependency — the proxy is Python's standard library only.

Why a proxy and not something deeper:

- It is the one place the app already controls the bytes: `ClearnetTransport`
  already takes a `proxy` URL, so the lane needs no new transport code to use
  it — the controller starts the proxy and hands its address to the transport.
- It works for the plain lane today and for the browser lane later (Playwright
  and Firefox both take a proxy setting). That is the follow-up, not this
  prototype.
- It cannot see inside TLS, which is a limit, not a bug (see §5). It shapes
  timing and chunking for encrypted traffic and size as well for plain HTTP.

What the proxy does, per mode (mode and block size come from settings; the
gaps and pad randomness are drawn fresh for each run, so no two runs shape
bytes identically — a first step toward the per-connection randomisation
lesson from Mullvad's DAITA, whose full form, reseeding per connection, is
a follow-up in §8):

- `pad` — plain-HTTP response bodies are padded with random bytes up to a
  multiple of the block size (512, 1,024 or 2,048 bytes, drawn per run), with
  an extra block added about a quarter of the time so an exact multiple does
  not itself leak the length. Encrypted traffic falls back to timing-only
  shaping (see §5).
- `block` (default) — bytes are held and released in blocks with small gaps
  between them. This is the ephemeral-blocking idea (Pulls et al., PoPETs
  2026): deliberate delay/blocking, not just padding. Under repeated failures
  the block size shrinks instead of the delays growing (backpressure), because
  bursty padding under a per-trace packets-per-second bottleneck makes delays
  explode (Break-Pad 0% → 332.6%, FRONT 0% → 111.2% in the same study).
- `fragment` — plain-HTTP bodies are sent as several chunks of random size
  with small gaps (the client-side analogue of Securitas-style fragmentation;
  also what a real browser's subresource burst looks like). Encrypted traffic
  is relayed in small chunks with gaps.
- `off` — the proxy still runs but passes bytes through untouched, so the
  cost of the proxy itself can be measured separately from the cost of shaping.

## 3. Options considered

### (a) Localhost shaping proxy in Python — chosen

Standard library only, no new heavy dependency, no privileges, no kernel
changes. It shapes the plain lane now and can shape the browser lane later.
Its honest limits are in §5.

### (b) Driving traffic through Tor and relying on Tor's own padding — rejected as the defence

Tor's own padding today is: nothing deployed. C Tor ships no Maybenot
padding machine; Proposal 344 (the unified threat model for Tor protocol
information leaks) is still Open; Arti 2.1.0 (March 2026) improved the
*mechanism* — first-hop padding can now treat all circuits on a channel as
one unit — but it is researcher-only (`circ-padding-manual` feature) with no
machines implemented. Mullvad's DAITA is a VPN product, not Tor. So there is
nothing in Tor to rely on, and the Tor lane keeps its existing behaviour.
The shaping proxy must never sit in front of Tor: the safety rails stay
(the Tor lane only visits `.onion` sites; ordinary noise and DNS never go
through Tor). When Tor one day ships Maybenot machines, the Tor lane can use
them; until then the proxy is the defence for the clearnet lanes.

### (c) Application-layer shaping only — partial, kept as the fallback

Request sizes and timing (what the scheduler and pacer already do) are the
cheapest shaping there is, and they stay: when the proxy is off, that is all
there is. But a packet observer still sees the real sizes of the requests the
app itself makes, so application-layer shaping alone is not a packet defence.
The proxy is the step from (c) to real packet shaping.

## 4. What the research says, and what this prototype takes from it

- **Ephemeral blocking beats padding-only** (Pulls et al., PoPETs 2026):
  blocking defences cut Deep Fingerprinting 89.0% → 10.2% and Random Forest
  90.1% → 14.7% at 97.5% bandwidth / 68.4% delay overhead, rising only to
  29.2% under infinite training. Padding-only fails the same test (Laserbeak
  93.5–95.9% accuracy vs 96.5% undefended). Taken: `block` is the default
  mode, and the 97.5% / 68.4% figures are the cost ceiling to report against,
  not a default to ship.
- **FRUGAL** (NDSS 2026, peer-reviewed): minimise the mutual information
  between traffic and its label by putting dummy packets where they reduce
  it most — Deep Fingerprinting 2.68% at 30% bandwidth overhead, under 1%
  at 80%. Taken: the *placement* lesson (spend dummy traffic at the front,
  the largest bursts and phase boundaries, not evenly). Not taken yet: the
  prototype injects no dummy requests — that needs a captured-trace store and
  mutual-information estimates first (spec items S-22, S-33, S-34). The proxy
  is the place dummy traffic would be injected later.
- **MUFFLER** (INFOCOM 2025): connection shuffling/splitting, 1% true
  positive rate at false positive rate 10⁻² with 2.17% bandwidth overhead.
  The principle transfers as *remap, don't pad*: the app already routes each
  identity through its own Tor circuit and its own proxy choice; per-visit
  remapping is the session-layer version of the same idea.
- **Securitas** (NSDI 2026, peer-reviewed): learning-guided fragmentation +
  insertion in the network, up to 95.89% accuracy reduction at 42.69× less
  bandwidth, +0.15 s page load. Not client-deployable — it needs the network
  data plane. Taken: fragmentation as a cheap client-side primitive
  (`fragment` mode), with the number explicitly *not* claimed for the client
  analogue.
- **ChameleonFlow** (MLCIPR 2025): padding-free QUIC stream multiplexing,
  96.3% → 35.8% at 8.7% bandwidth / 11.2% latency on 100,000 real traces.
  Taken: splitting/multiplexing is a cheap primitive; not taken: the app has
  no QUIC client, so this stays a design input.
- **Nym** (PoPETs 2026): mix delays that merely separate inbound from
  outbound packets *help* the attacker (Tik-Tok F1 0.91 → 0.98 at 100 ms
  delay). Taken: block gaps must blur direction boundaries, not create a
  clean request/response gap — the proxy shapes both directions of a tunnel
  with the same gate, and gaps stay small.
- **ESPRESSO is contested, not settled**: 88% true positive rate at false
  positive rate 10⁻⁵ in the original paper, 8% in an independent critical
  evaluation. No single flow-correlation number is cited as fact anywhere in
  this design or the code.

Paper parameters for Chameleon, Adaptive Tamaraw, FRUGAL and Palette are
Grok-reported and not independently verified; the full papers are needed
before any of them becomes a target number in code.

## 5. Honest limits

- **HTTPS is opaque.** For an encrypted tunnel (CONNECT) the proxy cannot pad
  content — padding inside TLS would need a man-in-the-middle that terminates
  TLS, which would break certificate validation and the user's trust. That is
  deliberately not built. For HTTPS the proxy shapes timing and chunking only.
  Since most noise traffic is HTTPS, `block` (timing) matters more than `pad`
  (size) in practice.
- **No dummy-request injection yet.** The prototype reshapes bytes that are
  already flowing; it does not add cover requests. FRUGAL-style placement is
  a follow-up needing a trace store.
- **No browser lane yet.** The browser (Playwright / your own Firefox) does
  not go through the proxy in this prototype. Wiring it is the next step
  (proxy setting on the browser transport).
- **No Tor lane.** See §3(b).
- **No defence claim.** Nothing here has been evaluated against a WF
  classifier. The prototype is measured for overhead only (see §6); the
  evaluation harness that would measure protection (spec S-34, FPR ≤ 10⁻⁵,
  leakage in bits) is a follow-up, and live-Tor evaluation is blocked: the
  sandbox cannot bootstrap Tor (TLS blocked), so it needs a Tor-capable
  machine.
- **Uploads pass through unshaped.** Request bodies (uploads) are forwarded
  as-is; shaping them is a follow-up.
- **Large responses are not padded.** Bodies over the 2 MB cap are relayed in
  blocks with gaps but not padded, so the proxy never holds a whole download
  in memory.

## 6. Overhead (measured locally, this prototype)

Measured Dec 4, 2026, on this machine against a local test page serving a
fixed 50 KB body, 20 fetches per setting, through the proxy on `127.0.0.1`
(script: one-off benchmark, not committed):

- Direct (no proxy): mean 2.6 ms, 50,000 bytes.
- Proxy, shaping off: mean 3.8 ms, 50,000 bytes — the proxy itself costs
  about a millisecond.
- Proxy, `pad` (1,024-byte blocks): mean 2.7 ms, 50,176 bytes (+176 bytes,
  +0.35%).
- Proxy, `fragment`: mean 197.5 ms, 50,000 bytes — one 2–15 ms gap per
  chunk, ~20 chunks for this body.
- Proxy, `block` (1,024-byte blocks, 2–15 ms gaps): mean 429.2 ms, 50,000
  bytes — one gap per block, 49 blocks for this body. The gaps dominate, as
  expected; the cost is delay, not bytes.

These are local-loopback numbers, not internet numbers, and they are the
prototype's cost, not a defence claim. The `block` delay is the price of the
only mode that has evidence behind it; it is opt-in for exactly that reason.
On a real page the same gaps apply per response, so a page with many
subresources pays the gap cost on each — the per-visit cost, not just the
per-response cost, is what the follow-up evaluation must measure.

## 7. Settings

On the clearnet transport (`config.yaml`, transports → clearnet):

- `packet_shaping: false` — route plain-lane visits through the local
  shaping proxy. Off by default; experimental.
- `packet_shaping_mode: block` — `pad` | `block` | `fragment`.
- `packet_block_bytes: 1024` — shaping block size in bytes (256 or more).
- `packet_shaping_port: 0` — local proxy port (0 = pick a free one).

The proxy binds `127.0.0.1` only — never the wider network. If it fails to
start, the run continues unshaped and the log says so; a failure is never
silent. There is no dashboard or desktop-app toggle yet — the setting is in
the settings file for now, and the toggle is a follow-up (house rule: a
setting added to one UI gets its twin in the other).

## 8. Follow-ups (not this prototype)

1. Browser lane through the proxy (Playwright / Firefox proxy setting).
2. Dashboard and desktop-app toggle for packet shaping.
3. Per-connection reseeding of the shaping profile (today: per run).
4. Dummy-request injection at MI-ranked positions (FRUGAL, spec S-22),
   once the trace store and leakage measurement (S-33, S-34) exist.
5. WF evaluation harness: captured traces, FPR ≤ 10⁻⁵, leakage in bits.
6. Upload shaping; shaping for the browser-off path (`build_lanes`
   constructing its own clearnet transport); test-visit path through the
   proxy.
7. Tor lane: revisit if Tor ever ships Maybenot machines (Proposal 344).
