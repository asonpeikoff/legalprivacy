# core_logic.R: the same rules as legalprivacy/core_logic.py, checked against tests/core_vectors.json
# run: Rscript tools/core_logic.R

if (!require("pacman")) install.packages("pacman") else require("pacman")
pacman::p_load(jsonlite)

# Tor ladder constants
PROBE_AT       <- 5 * 60
NEWID_AT       <- 8 * 60
RESTART_AT     <- 11 * 60
RESET_AT       <- 13 * 60
ALARM_AT       <- 15 * 60
AGAIN          <- 10 * 60
RETEST_NEWID   <- 20
RETEST_RESTART <- 30
RESET_GAP      <- 120
MIN_GAP        <- 45
RETEST_FAILED  <- 60
LAD_DRAWS      <- 10
SCALE_LO       <- 0.6
SCALE_HI       <- 1.5

# DNS constants
DNS_FACTOR_LO   <- 0.75
DNS_FACTOR_HI   <- 1.5
RTT_HISTORY     <- 3
MAX_SHARE       <- 0.50
DISPUTED_WEIGHT <- 0.3

# Tor connecting constants
POST_READY_DEAD     <- 90
NEWNYM_GRACE        <- 20
RETRY_DELAY         <- 2
MAX_BACKOFF         <- 600
ROUND_BACKOFF_FIRST <- 30
STALL_SECS          <- 90
REFUSED_SECS        <- 20

# keep-alive constants
BACKOFF_FIRST   <- 5
BACKOFF_MAX     <- 300
TOR_START_FLOOR <- 60

# onion failure constants
ONION_STREAK          <- 4
ONION_FIX_EVERY       <- 300
NODESC_STREAK         <- 2
NODESC_RESTART_STREAK <- 4
NODESC_EVERY          <- 90
TOR_RECOVER_EVERY     <- 10

# patience constants
RETRY_CHANCE       <- 0.80
NEWID_FIRST_CHANCE <- 0.15

# health constants
UNHEALTHY_PER_10_MIN <- 3

# Tor ladder
scale <- function(u) SCALE_LO + (SCALE_HI - SCALE_LO) * u

draw_ladder_times <- function(u) {
  if (length(u) < LAD_DRAWS) stop("need ", LAD_DRAWS, " numbers")
  centres <- c(PROBE_AT, NEWID_AT, RESTART_AT, RESET_AT, ALARM_AT)
  ordered <- sort(centres * scale(u[1:5]))
  for (i in 2:5) ordered[i] <- max(ordered[i], ordered[i - 1] + MIN_GAP)
  list(probe          = ordered[1],
       newid          = ordered[2],
       restart        = ordered[3],
       reset          = ordered[4],
       alarm          = ordered[5],
       again          = AGAIN * scale(u[6]),
       retest_newid   = RETEST_NEWID * scale(u[7]),
       retest_restart = RETEST_RESTART * scale(u[8]),
       reset_gap      = RESET_GAP * scale(u[9]),
       retest_failed  = RETEST_FAILED * scale(u[10]))
}

ladder_decide <- function(step, idle, t, busy, probe_pending, since_restart) {
  if (idle >= t$alarm && step >= 4 && since_restart >= t$again && !busy) step <- 2
  if (idle >= t$reset && step == 3 && !busy && since_restart >= t$reset_gap)
    return(list(action = "reset", step = 4))
  if (idle >= t$restart && step < 3 && !busy && !probe_pending)
    return(list(action = "restart", step = 3))
  if (idle >= t$newid && step < 2 && !busy && !probe_pending)
    return(list(action = "newid", step = 2))
  if (idle >= t$probe && step < 1 && !busy && !probe_pending)
    return(list(action = "probe", step = 1))
  list(action = NULL, step = step)
}

alarm_on <- function(idle, t) idle >= t$alarm

# DNS
dns_cutoff <- function(slow_ms, u) slow_ms * (DNS_FACTOR_LO + (DNS_FACTOR_HI - DNS_FACTOR_LO) * u)

smooth_rtt <- function(history, answered, rtt_ms) {
  if (answered && !is.null(rtt_ms)) {
    history <- tail(c(history, rtt_ms), RTT_HISTORY)
    return(list(history = history, speed = min(history)))
  }
  list(history = numeric(0), speed = rtt_ms)
}

is_usable <- function(verdict, checked, ok, rtt_ms, fast_only, cutoff, any_checked) {
  if (verdict %in% c("hijack", "disagrees")) return(FALSE)
  if (!checked) return(!fast_only || !any_checked)
  rtt <- if (is.null(rtt_ms)) 0 else rtt_ms
  ok && (!fast_only || rtt <= cutoff)
}

cap_share <- function(pool, recent) {
  if (length(pool) < 3 || length(recent) < 10) return(pool)
  keep <- pool[sapply(pool, function(ip) sum(recent == ip) / length(recent) <= MAX_SHARE)]
  if (length(keep) > 0) keep else pool
}

choice_weights <- function(weights, disputed) weights * ifelse(disputed, DISPUTED_WEIGHT, 1)

first_pool <- function(fast_primaries, fallbacks, slow_primaries) {
  for (pool in list(fast_primaries, fallbacks, slow_primaries)) if (length(pool) > 0) return(pool)
  list()
}

# Tor connecting
way_ladder <- function(configured, auto, has_own_bridges, usable) {
  order <- c(configured, if (auto) c("off", "obfs4", "snowflake", "meek", "custom"))
  out   <- character(0)
  for (m in order) {
    if (m %in% out || (m == "custom" && !has_own_bridges)) next
    if (m != "off" && !isTRUE(usable[[m]])) next
    out <- c(out, m)
  }
  if (length(out) > 0) out else "off"
}

next_way <- function(ladder, current) {
  i <- match(current, ladder)
  if (is.na(i)) ladder[1] else ladder[i %% length(ladder) + 1]
}

recover_step <- function(attempt, rounds, ladder_len, retry_delay = RETRY_DELAY, max_backoff = MAX_BACKOFF, u = 4 / 9) {
  attempt <- attempt + 1
  delay   <- retry_delay
  wipe    <- FALSE
  if (attempt >= ladder_len) {
    attempt <- 0
    rounds  <- rounds + 1
    delay   <- min(ROUND_BACKOFF_FIRST * 2^(rounds - 1), max_backoff)
    wipe    <- TRUE
  }
  list(attempt = attempt, rounds = rounds, delay = delay * scale(u), wipe = wipe)
}

post_ready_step <- function(dead_secs, newnym_sent, dead_limit, grace_limit) {
  if (!newnym_sent && dead_secs >= dead_limit) return("newnym")
  if (newnym_sent && dead_secs >= dead_limit + grace_limit) return("recover")
  "wait"
}

stuck <- function(state, secs_since_progress, secs_refused, pct) {
  if (state == "error") return("Tor stopped")
  if (!is.null(secs_refused) && secs_refused > REFUSED_SECS && pct < 10)
    return("every bridge was refused by the avoid list")
  if (secs_since_progress > STALL_SECS) return("no progress")
  NULL
}

# keep-alive
backoff        <- function(tries) if (tries <= 0) 0 else min(BACKOFF_MAX, BACKOFF_FIRST * 2^(tries - 1))
tor_start_wait <- function(tries) max(TOR_START_FLOOR, backoff(tries))

# onion failures
onion_trouble <- function(streak, now, fix_times, gap = ONION_FIX_EVERY) {
  streak <- streak + 1
  if (streak < ONION_STREAK) return(list(level = NULL, streak = streak, fixes = fix_times))
  if (length(fix_times) > 0 && now - tail(fix_times, 1) < gap)
    return(list(level = NULL, streak = streak, fixes = fix_times))
  recent <- fix_times[now - fix_times < 3600]
  level  <- if (length(recent) >= 1) 2 else 1
  list(level = level, streak = 0, fixes = c(recent, now))
}

nodesc <- function(streak, now, last_fix_at, gap = NODESC_EVERY) {
  streak <- streak + 1
  if (streak < NODESC_STREAK || now - last_fix_at < gap)
    return(list(level = NULL, streak = streak, last = last_fix_at))
  level <- if (streak >= NODESC_RESTART_STREAK && last_fix_at != 0) 2 else 1
  list(level = level, streak = if (level == 2) 0 else streak, last = now)
}

may_ask_for_identity <- function(now, last_at) is.null(last_at) || now - last_at >= TOR_RECOVER_EVERY

# patience
patience <- function(r, is_onion, already_retried, site_dead, retried_count, streak, limit) {
  retry  <- is_onion && !already_retried && retried_count < 500 && r < RETRY_CHANCE && !site_dead
  streak <- streak + 1
  if (retry && r < NEWID_FIRST_CHANCE) streak <- limit
  list(retry = retry, streak = streak, reconnect = streak >= limit)
}

# health
tor_health <- function(fix_times, now, last_error, managed, bridges_off, ready, level) {
  fixes     <- c(fix_times[now - fix_times < 3600], now)
  unhealthy <- sum(now - fixes < 600) >= UNHEALTHY_PER_10_MIN
  bridges   <- (unhealthy || grepl("introduction point", tolower(last_error), fixed = TRUE)) && managed && bridges_off
  if (bridges) level <- 2
  if (!ready)  level <- max(level, 2)
  list(fixes = fixes, unhealthy = unhealthy, bridges = bridges, level = level)
}

# checking against the Python answers
args <- commandArgs(trailingOnly = FALSE)
here <- dirname(sub("--file=", "", args[grep("--file=", args)]))
if (length(here) == 0 || here == "") here <- "tools"
V <- fromJSON(file.path(here, "..", "tests", "core_vectors.json"), simplifyVector = FALSE)

fails  <- 0
total  <- 0
near   <- function(a, b) isTRUE(all.equal(as.numeric(a), as.numeric(b), tolerance = 1e-9))
same   <- function(a, b) identical(as.character(unlist(a)), as.character(unlist(b)))
check  <- function(name, ok, detail = "") {
  total <<- total + 1
  if (!isTRUE(ok)) {
    fails <<- fails + 1
    cat("FAIL", name, detail, "\n")
  }
}
num    <- function(x) if (is.null(x)) NULL else as.numeric(x)

for (k in V$draw_ladder_times) {
  got <- draw_ladder_times(unlist(k$u))
  for (n in names(k$out)) check(paste("draw_ladder_times", n), near(got[[n]], k$out[[n]]))
}

t0 <- V$ladder_decide$t
for (k in V$ladder_decide$cases) {
  a   <- k$`in`
  got <- ladder_decide(a$step, a$idle, t0, a$busy, a$probe_pending, a$since_restart)
  check("ladder_decide action", same(got$action, k$action), paste(unlist(a), collapse = " "))
  check("ladder_decide step", got$step == k$step, paste(unlist(a), collapse = " "))
  check("alarm_on", alarm_on(a$idle, t0) == k$alarm)
}

for (k in V$dns_cutoff) check("dns_cutoff", near(dns_cutoff(k$slow_ms, k$u), k$out))

for (seq in V$smooth_rtt) {
  hist <- numeric(0)
  for (row in seq) {
    got  <- smooth_rtt(hist, row$ok, num(row$rtt))
    hist <- got$history
    check("smooth_rtt speed", same(got$speed, row$speed))
    check("smooth_rtt history", same(got$history, row$history))
  }
}

for (k in V$is_usable) {
  a <- k$`in`
  check("is_usable", is_usable(a$verdict, a$checked, a$ok, num(a$rtt_ms), a$fast_only, a$cutoff, a$any_checked) == k$out,
        paste(unlist(a), collapse = " "))
}

for (k in V$cap_share) check("cap_share", same(cap_share(unlist(k$pool), unlist(k$recent)), k$out))

for (k in V$choice_weights) check("choice_weights", near(choice_weights(unlist(k$weights), unlist(k$disputed)), unlist(k$out)))

for (k in V$first_pool) check("first_pool", same(first_pool(k$a, k$b, k$c), k$out))

for (k in V$way_ladder) {
  a <- k$`in`
  check("way_ladder", same(way_ladder(a$configured, a$auto, a$has_own_bridges, a$usable), k$out), paste(unlist(a), collapse = " "))
}

for (k in V$next_way) check("next_way", next_way(unlist(k$ladder), k$current) == k$out)

for (k in V$recover_step) {
  got <- recover_step(k$`in`[[1]], k$`in`[[2]], k$`in`[[3]], u = k$`in`[[4]])
  check("recover_step", near(unlist(got[1:3]), unlist(k$out[1:3])) && got$wipe == k$out[[4]])
}

for (k in V$post_ready_step) {
  a <- k$`in`
  check("post_ready_step", post_ready_step(a$dead_secs, a$newnym_sent, a$dead_limit, a$grace_limit) == k$out)
}

for (k in V$stuck) {
  a   <- k$`in`
  got <- stuck(a$state, a$secs_since_progress, num(a$secs_refused), a$pct)
  check("stuck", same(got, k$out), paste(unlist(a), collapse = " "))
}

for (k in V$backoff) {
  check("backoff", near(backoff(k$tries), k$backoff))
  check("tor_start_wait", near(tor_start_wait(k$tries), k$tor_start_wait))
}

streak <- 0
fixes  <- numeric(0)
for (k in V$onion_trouble) {
  got    <- onion_trouble(streak, k$now, fixes, k$gap)
  streak <- got$streak
  fixes  <- got$fixes
  check("onion_trouble level", same(got$level, k$level))
  check("onion_trouble streak", got$streak == k$streak)
  check("onion_trouble fixes", same(got$fixes, k$fixes))
}

streak <- 0
last   <- 0
for (k in V$nodesc) {
  got    <- nodesc(streak, k$now, last, k$gap)
  streak <- got$streak
  last   <- got$last
  check("nodesc level", same(got$level, k$level))
  check("nodesc streak", got$streak == k$streak)
  check("nodesc last", near(got$last, k$last))
}

for (k in V$may_ask_for_identity) check("may_ask_for_identity", may_ask_for_identity(k$now, num(k$last)) == k$out)

for (k in V$patience) {
  a   <- k$`in`
  got <- patience(a$r, a$is_onion, a$already_retried, a$site_dead, a$retried_count, a$streak, a$limit)
  check("patience", got$retry == k$out$retry && got$streak == k$out$streak && got$reconnect == k$out$reconnect)
}

for (k in V$tor_health) {
  a   <- k$`in`
  got <- tor_health(unlist(a$fix_times), a$now, a$last_error, a$managed, a$bridges_off, a$ready, a$level)
  check("tor_health", same(got$fixes, k$out$fixes) && got$unhealthy == k$out$unhealthy &&
                      got$bridges == k$out$bridges && got$level == k$out$level)
}

cat(total - fails, "of", total, "checks match the Python\n")
if (fails > 0) quit(status = 1)
