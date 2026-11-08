/* Live newsroom: keeps the front page as fresh as the wires.
 *
 * 1. The headline ticker (built server-side, duplicated for a seamless
 *    loop) gets its scroll animation here.
 * 2. /news/live/ is polled every 10 seconds with the cursor taken from
 *    the newest story the reader is already looking at. Everything the
 *    heartbeat returns was therefore published *after* the page
 *    rendered: those stories are inserted at the top of the grid with a
 *    NEW flag, and a toast on the red pill announces the count.
 * 3. A heartbeat line says how long ago the page was updated, and going
 *    offline is shown honestly rather than spinning forever.
 *
 * Polling rather than WebSockets on purpose: the page is read-only, the
 * payload is a handful of teasers from a shared cache, and a socket
 * would cost more than the three facts it carries.
 *
 * The server decides what each reader may receive - free-slot readers
 * are told *how many* stories arrived but never sent them, so polling
 * can never grow the page past the paywall.
 */
(function () {
  "use strict";

  var POLL_MS = 10000;
  var TOAST_MS = 15000;

  document.addEventListener("DOMContentLoaded", function () {
    var bar = document.querySelector(".live-bar[data-live]");
    if (!bar) return;

    var feed = document.querySelector("[data-live-feed]");
    var badge = bar.querySelector("[data-live-badge]");
    var status = bar.querySelector("[data-live-status]");
    var pill = bar.querySelector("[data-live-pill]");
    var liveUrl = bar.dataset.url;

    // Cursor: the newest story on screen. Anything the heartbeat returns
    // is newer than this, so there is nothing to de-duplicate by hand.
    var cursor = bar.dataset.since || "";
    // The grid keeps its shape: a story in pushes the last one out.
    var maxCards = feed ? feed.querySelectorAll(".story-card").length : 0;

    var flashTimer = null;
    var offline = false;
    var lastUpdate = new Date();

    /* -------------------------------------------------- relative time */
    function agoText(date) {
      var seconds = Math.max(0, Math.round((Date.now() - date.getTime()) / 1000));
      if (seconds < 45) return "Updated just now";
      if (seconds < 90) return "Updated a minute ago";
      var minutes = Math.round(seconds / 60);
      if (minutes < 60) {
        return "Updated " + minutes + (minutes === 1 ? " minute ago" : " minutes ago");
      }
      var hours = Math.round(minutes / 60);
      return "Updated " + hours + (hours === 1 ? " hour ago" : " hours ago");
    }

    function refreshStatus() {
      if (!status) return;
      status.textContent = offline
        ? "Offline - showing the last update"
        : agoText(lastUpdate);
      status.setAttribute("datetime", lastUpdate.toISOString());
    }

    function heartbeat() {
      lastUpdate = new Date();
      if (offline) {
        offline = false;
        bar.classList.remove("is-offline");
        if (badge) badge.lastChild.nodeValue = " Live";
      }
      refreshStatus();
    }

    /* -------------------------------------------------------- the pill */
    function setPill(text, isToast) {
      if (!pill) return;
      window.clearTimeout(flashTimer);
      pill.textContent = text;
      // A toast reports; only "Refresh" is a control.
      pill.dataset.action = isToast ? "toast" : "refresh";
      pill.classList.toggle("is-sticky", !!isToast);
      if (isToast) {
        flashTimer = window.setTimeout(function () {
          setPill("Refresh", false);
        }, TOAST_MS);
      }
    }

    /* ----------------------------------------------------- the ticker */
    var track = document.querySelector(".ticker-track");
    if (track && track.children.length > 1) {
      // The template already rendered the items twice for the loop.
      track.classList.add("ticker-track--scroll");
    }

    /* --------------------------------------------------- incoming card */
    function makeCard(item) {
      var card = document.createElement("article");
      card.className = "story-card is-fresh";

      var media = document.createElement("div");
      media.className = "story-media";
      if (item.image) {
        var img = document.createElement("img");
        img.src = item.image;
        img.alt = "";
        img.loading = "lazy";
        media.appendChild(img);
      } else {
        var fallback = document.createElement("div");
        fallback.className = "headline-fallback";
        var label = document.createElement("span");
        label.textContent = item.desk;
        fallback.appendChild(label);
        media.appendChild(fallback);
      }
      var flag = document.createElement("span");
      flag.className = "story-flag story-flag--new";
      flag.textContent = "New";
      media.appendChild(flag);

      var text = document.createElement("div");
      text.className = "story-text";

      var kicker = document.createElement("div");
      kicker.className = "kicker";
      var desk = document.createElement("a");
      desk.href = item.desk_url;
      desk.textContent = item.desk;
      var dot = document.createElement("span");
      dot.className = "kicker-dot";
      dot.setAttribute("aria-hidden", "true");
      var time = document.createElement("time");
      time.dateTime = item.published_at;
      time.textContent = "Just now";
      kicker.appendChild(desk);
      kicker.appendChild(dot);
      kicker.appendChild(time);

      var heading = document.createElement("h3");
      heading.className = "story-title";
      var link = document.createElement("a");
      link.href = item.url;
      link.textContent = item.title;
      heading.appendChild(link);

      var teaser = document.createElement("p");
      teaser.className = "story-teaser";
      teaser.textContent = item.teaser || "";

      text.appendChild(kicker);
      text.appendChild(heading);
      text.appendChild(teaser);

      var foot = document.createElement("div");
      foot.className = "story-foot";
      var readOn = document.createElement("a");
      readOn.className = "read-on";
      readOn.href = item.url;
      readOn.appendChild(document.createTextNode("Read story "));
      var arrow = document.createElement("span");
      arrow.setAttribute("aria-hidden", "true");
      arrow.textContent = "\u2192";
      readOn.appendChild(arrow);
      foot.appendChild(readOn);
      if (item.source === "feed") {
        var wire = document.createElement("span");
        wire.className = "muted-note";
        wire.textContent = "Wire";
        foot.appendChild(wire);
      }

      card.appendChild(media);
      card.appendChild(text);
      card.appendChild(foot);
      return card;
    }

    function insertCards(items) {
      if (!feed || !items.length) return;
      var anchor = feed.firstElementChild;
      items.forEach(function (item) {
        var card = makeCard(item);
        if (anchor) {
          feed.insertBefore(card, anchor);
        } else {
          feed.appendChild(card);
        }
      });
      // Keep the front page's shape: the oldest cards fall off the end.
      if (maxCards > 0) {
        var cards = feed.querySelectorAll(".story-card");
        for (var i = maxCards; i < cards.length; i++) cards[i].remove();
      }
    }

    /* -------------------------------------------------------- the poll */
    function poll() {
      var url =
        liveUrl +
        (liveUrl.indexOf("?") > -1 ? "&" : "?") +
        "since=" +
        encodeURIComponent(cursor);
      fetch(url, {
        headers: { "X-Requested-With": "XMLHttpRequest" },
        credentials: "same-origin",
      })
        .then(function (response) {
          if (!response.ok) throw new Error(response.status);
          return response.json();
        })
        .then(function (data) {
          heartbeat();

          var arrived = parseInt(data.new_count, 10) || 0;
          var stories = data.stories || [];

          if (arrived > 0) {
            insertCards(stories);
            setPill(
              arrived === 1
                ? "1 new story"
                : arrived + " new stories",
              true
            );
          }

          // Advance the cursor to the newest story known to the server,
          // never backwards, so a quiet poll cannot re-announce history.
          if (data.latest) {
            var newest = new Date(data.latest);
            if (!isNaN(newest)) {
              var current = new Date(cursor || 0);
              if (isNaN(current) || newest > current) cursor = data.latest;
            }
          } else if (!cursor) {
            cursor = "";
          }
          if (!cursor && stories.length) {
            // No cursor was sent and the server described its newest:
            // adopt it so the next poll only reports newer stories.
            cursor = stories[0].published_at;
          }
        })
        .catch(function () {
          offline = true;
          bar.classList.add("is-offline");
          if (badge) badge.lastChild.nodeValue = " Offline";
          refreshStatus();
        });
    }

    if (pill) {
      pill.addEventListener("click", function () {
        if (this.dataset.action === "refresh") window.location.reload();
      });
    }

    refreshStatus();
    window.setInterval(refreshStatus, 15000);
    window.setInterval(poll, POLL_MS);
    // Re-sync quickly after load rather than waiting out a whole cycle.
    window.setTimeout(poll, 5000);
  });
})();
