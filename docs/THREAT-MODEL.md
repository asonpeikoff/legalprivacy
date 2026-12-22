# What legalPrivacy protects against, and what it doesn't

Written after Daniel Howe (TrackMeNot, AdNauseam) asked the right first question: *what is the threat model?* Noise
only helps against an observer who learns from patterns in what you do. Different observers see different things, so
each needs different noise. This page names them, says which parts of legalPrivacy answer each, and says plainly what
is out of reach.

## The observers

| Who is watching | What they see | What helps | Where in legalPrivacy |
|---|---|---|---|
| **Your network** (ISP, mobile carrier, the Wi-Fi you're on, anyone tapping the line) | Which hosts you reach and when (DNS names, TLS server names, IP addresses, volume and timing), not page contents | Many believable visits and lookups from your address, at human hours, so your real ones are a few among many and your rhythm is blurred | Desktop app: page visits in a real browser, DNS noise with page-load bursts, sittings and idle gaps, persona hours, "keep my total traffic steady", Tor noise if you use Tor |
| **Your DNS resolver** | Every name you look up | Lookups for many ordinary names, shaped like a browser's (A, AAAA, HTTPS, the page's own extra names) | DNS noise, Spray and Pray, your choice of encrypted resolvers |
| **Search engines** profiling *you* (signed in, or by cookie) | Every query tied to your account or cookie | Decoy queries that carry *your* cookies, in your own browser, on topics near yours | The browser extension with "Count them as mine" (the TrackMeNot approach). The desktop app's searches are *not* tied to your account: they come from separate made-up people |
| **Search engines and sites** profiling *the address* | Queries and visits from your IP without a login | Searches from several made-up people with their own engines, browsers and cookies | Desktop app search noise; extension with "Keep them apart" |
| **Ad networks and data brokers** | Which pages carry their tags when you load them | Real page loads in a real browser, with their scripts allowed to run | The app's real-browser lane. Ad and tracker hosts are deliberately *not* blocked in the noise browser; only hosts spreading malware are |
| **Someone looking for one topic** in your searches (a health worry, a legal matter, a visa) | Your searches on that topic | Noise *about that topic and its neighbours*, in runs like a person's; noise on unrelated subjects does nothing here | Cover topics (Settings -> Persona), in the app and the extension |
| **Someone who sees that you use Tor** | That you connect to Tor, how much, when | Tor traffic at other times too, so your own Tor use is not the only Tor use from your address | The Tor lane (onion sites only). It is not meant to make you more anonymous inside Tor, where you already are |

## What it does not do

- It does not hide what you do. Your real traffic is still there; the noise makes it harder to single out and to profile.
- It does not defeat an observer who can tell noise from you by something legalPrivacy cannot imitate (your own
  logins, the exact devices in your home, content inside encrypted pages). The Proof tab measures how distinguishable
  the noise is so you can see, rather than trust.
- It does not act in your accounts. The app never signs in by itself (the optional signed-in accounts are ones you
  sign into by hand, and those visits only read); the extension sends your cookies only if you choose that.
- It does not route ordinary web noise through Tor exits, and never runs an exit relay.
- Router- and CDN-level fingerprinting of the machine itself is out of scope.
- It does not hide its own files from someone using your computer. If you turn on saved traffic history (off by
  default), that file lists exactly which requests were noise, so whoever reads it can separate them from your real
  traffic. It is not encrypted; leave it off, or use full-disk encryption, if that matters.

## Choosing

- **Mostly worried about your ISP or network?** The desktop app with its defaults.
- **Mostly worried about a search engine's profile of you?** Add the browser extension and choose "Count them as mine".
- **One topic you'd rather not stand out?** Add it, and two or three ordinary topics next to it, as cover topics.
- **Use Tor yourself?** Leave the Tor lane on.
