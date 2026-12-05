# Traffic Analysis Defence — Concepts

> The ideas behind the defence: the two layers of network traffic, what an
> observer can learn at each layer, what the research of December 2026 actually
> says works, and what legalPrivacy does about it. Every term is defined in
> [TRAFFIC-ANALYSIS-GLOSSARY.md](TRAFFIC-ANALYSIS-GLOSSARY.md).

## The one idea this page exists to say

Every request your computer makes is **packets on the wire**. There is no such
thing as request traffic without a packet layer: the request is *what* you asked
for, the packets are *how it travelled* — their sizes, their timing, their order.
A defence that shapes only the requests and ignores the packets is defending half
the traffic. The noise legalPrivacy generates has a packet layer too, and that
layer has to be shaped, not ignored. That is not optional, and it is not a
different product: it is the same noise, seen at the level the strongest attackers
actually look at.

An earlier draft of this work described packet-layer work as a different product.
That was wrong, and this page corrects it. The packet layer is in scope. What is
true is that the current release does most of its shaping at the request layer
and the browser lane, and the packet shaping is the work now under way — see
"Where the app stands today".

## The two layers

### Request layer — what, when, in what order

The request layer is the log a website, a search engine, a DNS resolver, or an
ISP's records would show: which sites you visited, which searches you ran, how
long you stayed, in what order, with what headers. An observer at this layer
learns about your interests and habits.

legalPrivacy's request-layer defence is **cover traffic**: believable background
traffic that mixes with your real traffic, so bulk analysis says less about you.
It works by being plausible — the right sites, the right cadence, the right
personas — and by being irregular, because a steady, machine-regular pattern is
itself a fingerprint.

### Packet layer — sizes, timing, order

The packet layer is what an observer watching the wire sees: a stream of packets
with sizes, gaps, and an order. From that stream alone, without ever decrypting
anything, an attacker can guess which site you loaded. That is **website
fingerprinting**: train a classifier on known sites' traffic traces, then match a
new trace against them. The best-known attacks are deep-learning classifiers
(Deep Fingerprinting, or DF; Tik-Tok, which uses timing alone; Var-CNN; and newer
multi-tab attacks such as Unravel, which disentangles several tabs at once and
reached an F1 score of 96.7% while seeing only 40% of the traffic).

The packet layer is also where **flow correlation** lives: matching a stream
entering a mix network or Tor with the stream coming out, by timing and volume.
And it is where the **TLS fingerprint** lives: the shape of the encrypted
handshake (JA4) identifies the software that made it — a real browser, or Python
`requests`, which is trivially distinguishable.

## What the research says works — December 2026

The December 2026 research (deep research, a Firecrawl sweep of every relevant
endpoint, Grok's relay answers, and the Consensus-browser deep cuts) converges on
a short list. Numbers are from the cited papers, with their settings; a number
without its setting means nothing.

**Padding alone is dead against a strong adaptive attacker.** Adding dummy packets
(padding) without changing anything else barely moves the attacker: padding-only
defences fall to 93.5–95.9% Laserbeak accuracy, against 96.5% with no defence at
all (Pulls et al., PoPETs 2026). WTF-PAD, the classic padding defence, drops Deep
Fingerprinting from about 91% to about 20% against a fixed attacker — but an
adaptive attacker that retrains on the defence recovers most of that.

**What does work is changing the shape, per connection, at high cost — or not
padding at all.** The defences that hold up share one idea: do not use the same
shape twice.

- **Ephemeral blocking** (Pulls et al., PoPETs 2026): short, random blocking
  (delays) per connection cuts DF from 89.0% to 10.2% and RF from 90.1% to 14.7%,
  at 97.5% bandwidth overhead and 68.4% delay overhead — and rises only to 29.2%
  under infinite training. Expensive, but it holds.
- **FRUGAL** (NDSS 2026): places padding where mutual information says the leak
  is, cutting DF to 2.68% at 30% bandwidth overhead, under 1% at 80%.
- **ChameleonFlow**: padding-free QUIC stream multiplexing — many streams share
  one connection so no single stream's shape survives — 96.3% down to 35.8% at
  8.7% bandwidth and 11.2% latency overhead on 100,000 real traces.
- **Securitas** (NSDI 2026): in-network fragmentation and insertion, up to 95.89%
  accuracy reduction at 42.69 times less bandwidth than padding, plus 0.15 seconds
  of page load.
- **MUFFLER**: connection shuffling and splitting with no padding at all — 1%
  true positive rate at a false positive rate of 10⁻², at 2.17% overhead.
- **Per-connection randomness is the deployable lesson.** DAITA v2 (Mullvad, relay
  selected, March 2025) draws a fresh shaping machine per connection; Maybenot
  machines can be derived fresh per connection in about 43.6 ± 4.7 ms. No DAITA v3
  has been found.
- **Morphing many-to-many (Chameleon, preprint):** morph your trace to look like a
  *different* site's trace, chosen at random — a DAAE attacker scores an F1 of
  35.19% against it, versus 88.22% against Adaptive Tamaraw.

**Two corrections to earlier headlines.** ESPRESSO's claimed 88% true positive
rate at a false positive rate of 10⁻⁵ is **contested, not settled**: an independent
critical evaluation found ESPRESSO and SUMo ineffective, at 8% and 12% accuracy.
And "Cloudflare-only" ECH was only the DNS-visible view: IMC 2026 active probing
found a large Meta deployment hidden from DNS. Both corrections are carried in the
Traffic Analysis Addendum and in the glossary.

**Behaviour matters as much as packets.** Scripted-trained models score under 10%
on human traffic, while LLM-agent traffic restores about 80% (Song et al., PoPETs
2026) — traffic made by an agent browsing like a person is far harder to tell
from real human traffic than scripted traffic is. And **persona fingerprinting**
(about 84% persona accuracy from 1,000-packet windows, preprint) means the
*person* behind the traffic can be fingerprinted, not just the site — which is why
per-session persona variation matters.

**Measurement matters more than any single defence.** Report leakage in bits
(WeFDE), not accuracy alone; measure on real traffic, guard-side, open-world, at
false positive rates of 10⁻⁵ or lower, against adaptive attackers. The GTT23
dataset (13.9 million circuits) and the CellShift / WFDefProxy live-Tor harnesses
are the current standard. No defence has been found holding the true positive rate
low against ESPRESSO-style flow correlation on live-Tor-derived data — that is an
open gap, stated plainly. In the app, the Proof tab's strong-attacker self-test
now reports **accuracy** (not just leakage in bits) at a false positive rate of
10⁻⁵ — one false alarm in 100,000 — alongside the true positive rate there,
because accuracy is the number a person can read. Until 100,000 of your visits
are recorded, that rate rests on your single highest-scoring visit, and the Proof
tab says so.

**The deep lineage.** This is not a new problem. Chaum (1981) defined mix
networks; Denker (2015) and Pulls (2026) reach the same verdict fourteen years
apart — only cover traffic and blocking at high overhead really work; and the
anonymity trilemma (Das et al., 2018) makes it close to a theorem: you cannot have
strong anonymity, low bandwidth overhead, and low delay all at once. Pick two.

**Military grade, honestly.** No publicly documented military-grade defence
deployment was found. The closest government-lab work (US Naval Research Lab
authors on GTT23, CellShift and ESPRESSO) is attack and measurement work, not a
deployed defence. Do not present it as one.

## Where the app stands today

Honestly, in layers:

- **Request layer — built.** Lanes, hourly mix, pacing (uniform gaps, diurnal
  curve, sittings), habits, personas, DNS bursts, a real browser lane, a Proof
  tab with a forward-split self-test. This is the working defence.
- **Packet layer — the shaping is in, the machine is not.** Six fixes landed
  (Dec 4, 2026): a fresh shaping profile per session per lane (the DAITA
  lesson); burst matching — the FRONT subresource-burst work, merged Dec 4, 2026
  as PR #220, verified and extended with Range fragmentation and shuffled order;
  the plain lane's TLS fingerprint fixed with a curl-based transport that
  impersonates a real browser, and the browser lane using your own browser most
  of the time; interleaving, so real and noise traffic share one timeline through
  shared sitting windows; the DNS oracle guard, so noise never looks up or visits
  a site you really visited, with noise DNS on the secure resolvers only by
  default; and accuracy reported at a false positive rate of 10⁻⁵ in the Proof
  tab. What is still missing is the packet-shaping machine itself — a local
  shaping proxy the traffic passes through, where sizes, timing, and order of
  individual packets are shaped deliberately. The six fixes above live at the
  request layer and in the transports; the proxy is the next work.
- **Not in the app, by decision:** QUIC cover (no QUIC client yet), email noise
  (planned future feature, separate low-priority thread), and any porting of
  denial-of-service methods (attack methods, refused, never to be adapted).

## Why both layers, in one paragraph

A request-log observer and a packet-trace observer are usually the same adversary
with two views of the same traffic. If the requests are plausible but the packets
are machine-regular, the packet view betrays the request view. If the packets are
shaped but the requests are implausible (wrong sites, wrong hours, one persona
doing everything), the request view betrays the packet view. Either layer alone is
a half-defence. The work is to make the two layers agree — the same believable
person, at both levels, every session, never the same twice.
