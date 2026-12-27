// Pushes to the Baran app from an opencode 2.x terminal: a question form or
// a permission request at once, the opening words of the reply when the
// session shown in this terminal finishes, and one line when its turn stops
// with an error. A subagent (a session with a parentID) sends no "finished"
// push; its questions and permission requests still go out: they wait for
// you like the root's own. Several can be open at once; the root's screen
// shows them one at a time, its own and its subagents', permission requests
// before forms and the oldest of a session first.
// Sending is done by `baran push`, which does nothing when no phone is set up.
//
// opencode's service tells every terminal about every session, and every
// terminal that showed the session sends its own push: two terminals on one
// session mean two pushes. Each terminal takes off the phones only what it
// sent itself; that is kept in memory only, so a push stays when its terminal
// is closed or this plugin is reloaded before the answer.
//
// Installed by `baran integrate opencode` into
// ~/.config/opencode/plugins/baran-push/, which fills in the path below.
// opencode loads every folder there as a terminal (TUI) plugin by its tui.js.
import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { homedir } from "node:os";
import { basename } from "node:path";

const BARAN = "@BARAN@";
// The most sessions one terminal remembers.
const CAP = 200;
// An error message goes to Apple's servers and a lock screen: nothing that
// looks like a credential may be in it.
const SECRET = /[A-Za-z0-9_\-+/=]{24,}|sk-|ghp_|Bearer |-----BEGIN/;

function excerpt(text) {
  return typeof text === "string" ? text.replace(/\s+/g, " ").trim().slice(0, 2000) : "";
}

// What a turn stopped with, for the phone: one line of at most 120
// characters with the home folder as `~`, or no detail at all.
function stopped(error) {
  let text = excerpt(error?.message);
  let home = "";
  try {
    home = homedir();
  } catch {}
  if (home.length > 1) text = text.split(home).join("~");
  return text && !SECRET.test(text) ? `Stopped: ${text.slice(0, 120)}` : "Stopped with an error.";
}

// `--id` for a push by its key (`form:<id>`, `done:<event id>`): the app takes
// off exactly that notification. A key `baran push` would not take keeps its
// kind and gets a hash of the rest; no id at all without the event's own.
function named(kind, id) {
  if (typeof id !== "string" || !id) return [];
  const key = `${kind}:${id}`;
  if (/^[A-Za-z0-9:._-]{1,64}$/.test(key)) return ["--id", key];
  return ["--id", `${kind}:${createHash("sha256").update(id).digest("hex").slice(0, 40)}`];
}

// Newest last; over the cap the oldest entry goes.
function keep(map, key, value) {
  map.delete(key);
  map.set(key, value);
  if (map.size > CAP) map.delete(map.keys().next().value);
}

// One `baran push`, over when the promise is: it never rejects, whatever
// became of the call.
function run(args) {
  return new Promise((resolve) => {
    try {
      const child = spawn(BARAN, ["push", ...args], { detached: true, stdio: "ignore" });
      child.on("error", resolve);
      child.on("exit", resolve);
      child.unref();
    } catch {
      resolve();
    }
  });
}

export default {
  id: "baran.push",
  setup(api) {
    let disposed = false;

    // At most one `baran push` of this terminal runs, and at most one clear
    // and one send wait for it in `next`, the clear first. Nothing is lost by
    // that: a phone shows only the newest push of a pane and the host keeps
    // one "waiting" note per pane, so an overtaken call would have had no
    // lasting effect. Two rules keep the phone right whatever the timing:
    //   a clear replaces everything that waits (what it would have taken off
    //   is never sent) and runs after the call in flight;
    //   a send replaces the send that waits, never the clear: the send may
    //   fail or be held back by `baran push` (the Mac in use, a phone that
    //   wants questions only), and what was answered would stay on the phone.
    // A sender that hangs holds only this slot back, never the terminal.
    let running = false;
    let next = null; // { clear: args | null, send: args | null }
    // The id of the last send that ran: a clear names that one, since the
    // send of what the slot held may have given way. After a send that
    // failed the clear names none and takes off whatever is there.
    let sent;
    const start = (args) => {
      running = true;
      const isClear = args[0] === "clear";
      if (isClear && sent) args = ["clear", "--id", sent, args[1]];
      run(args).then((code) => {
        running = false;
        sent = !isClear && code === 0 && args[1] === "--id" ? args[2] : undefined;
        if (!next) return;
        const { clear, send } = next;
        next = clear && send ? { clear: null, send } : null;
        start(clear ?? send);
      });
    };
    const call = (args) => {
      if (!running) start(args);
      else if (args[0] === "clear") next = { clear: args, send: null };
      else next = { clear: next?.clear ?? null, send: args };
    };

    // What this terminal has on the phone. A pane has one notification there
    // and one "waiting" note on the host, and every push replaces it, so one
    // slot says it all: nothing, the question or permission request `key`
    // (`form:<id>`, `permission:<id>`) of `session`, or, with no `key`, the
    // "finished" or error push of `session`. `baran push clear` goes out only
    // when what the slot holds is over; a question that an earlier push
    // replaced is not counted, so its answer clears nothing.
    let slot; // { key, session } | { session } | undefined
    const ask = (kind, id, session, body) => {
      slot = { key: `${kind}:${id}`, session };
      call(["send", ...named(kind, id), "--kind", "ask", title(), body]);
    };
    const off = (over) => {
      if (!slot || !over(slot)) return;
      slot = undefined;
      call(["clear", title()]);
    };
    // The turn of `id` is over, so its question waits no more. A permission
    // request of a turn cut short gets no reply event: this is its only end.
    // The event names the session that ran, a subagent by its own id.
    const turnOver = (id) => off((held) => held.key !== undefined && held.session === id);

    const directory = () => {
      try {
        return api.location?.directory || process.cwd();
      } catch {
        return process.cwd();
      }
    };
    const title = () => `opencode · ${basename(directory()) || "opencode"}`;

    // session.created may arrive before the terminal's own cache has the session.
    const parents = new Map();
    const session = (id) => {
      try {
        return api.data.session.get(id);
      } catch {
        return undefined;
      }
    };
    const parentOf = (id) => session(id)?.parentID ?? parents.get(id);
    const rootOf = (id) => {
      const seen = new Set();
      while (typeof id === "string" && !seen.has(id)) {
        seen.add(id);
        const parent = parentOf(id);
        if (!parent) return id;
        id = parent;
      }
      return undefined;
    };

    // The push names the herdr pane of the terminal that sends it, and a tap
    // on the phone opens that pane. So this terminal pushes only for sessions
    // that were on its screen (looked up on every event: the router tells of
    // no change).
    const shown = new Map();
    const look = () => {
      try {
        const route = api.ui.router.current();
        const root = route?.type === "session" ? rootOf(route.sessionID) : undefined;
        if (root) keep(shown, root, true);
      } catch {}
    };
    const mine = (id) => {
      const root = rootOf(id);
      return root !== undefined && shown.has(root);
    };

    const asked = (kind, id, sessionID, body) => {
      if (mine(sessionID)) ask(kind, id, sessionID, body);
    };
    const replied = (name) => off((held) => held.key === name);

    // Sessions whose turn in progress has had its end told, and how.
    const ended = new Map();
    const lastReply = (id) => {
      try {
        const messages = api.data.session.message.list(id) ?? [];
        for (let i = messages.length - 1; i >= 0; i--) {
          const message = messages[i];
          if (message?.type !== "assistant") continue;
          const text = (message.content ?? []).filter((part) => part?.type === "text")
            .map((part) => part.text ?? "").join("\n");
          if (excerpt(text)) return excerpt(text);
        }
      } catch {}
      return "";
    };
    const childRunning = (id) => {
      try {
        return api.data.session.family(id).some((child) => child !== id &&
          parentOf(child) === id && api.data.session.status(child) === "running");
      } catch {
        return false;
      }
    };
    const finished = (id, how, body, event) => {
      // A subagent's end is its parent's business, not the phone's.
      if (parentOf(id) || !mine(id)) return;
      keep(ended, id, how);
      // A question of another session is on the phone: this push would take
      // its place. It is not sent later either; whoever answers that
      // question is at this terminal.
      if (slot?.key !== undefined) return;
      slot = { session: id };
      call(["notify", ...named(how, event?.id), title(), body]);
    };

    const handlers = {
      "session.created": (data) => {
        if (data.sessionID && data.parentID) keep(parents, data.sessionID, data.parentID);
      },
      "session.deleted": (data) => {
        const id = data.sessionID;
        parents.delete(id);
        for (const [child, parent] of parents) if (parent === id) parents.delete(child);
        shown.delete(id);
        ended.delete(id);
        off((held) => held.session === id);
      },
      "form.created": (data) => {
        const form = data.form ?? {};
        const field = Array.isArray(form.fields) ? form.fields[0] : undefined;
        const question = excerpt(field?.description || field?.title || form.title).slice(0, 200);
        asked("form", form.id, form.sessionID, question ? `Asks: ${question}` : "Has a question for you.");
      },
      "form.replied": (data) => replied(`form:${data.id}`),
      "form.cancelled": (data) => replied(`form:${data.id}`),
      "permission.asked": (data) => {
        const what = Array.isArray(data.resources) ? data.resources.join("; ") : "";
        const detail = excerpt(`${data.action ?? ""} ${what}`).slice(0, 120);
        asked("permission", data.id, data.sessionID, "Needs permission" + (detail ? `: ${detail}` : ""));
      },
      "permission.replied": (data) => replied(`permission:${data.requestID}`),
      "session.execution.started": (data) => {
        ended.delete(data.sessionID);
        // You went on, here or from a phone: the "finished" push comes off.
        off((held) => held.key === undefined && held.session === data.sessionID);
      },
      "session.execution.interrupted": (data) => off((held) => held.session === data.sessionID),
      "session.execution.succeeded": (data, event) => {
        turnOver(data.sessionID);
        // The turn that stopped with an error was told as that.
        if (ended.get(data.sessionID) === "error") return;
        // A subagent still at work wakes its parent again: not finished yet.
        if (childRunning(data.sessionID)) return;
        finished(data.sessionID, "done", lastReply(data.sessionID) || "Finished and is waiting for you.", event);
      },
      "session.execution.failed": (data, event) => {
        turnOver(data.sessionID);
        if (ended.has(data.sessionID)) return;
        finished(data.sessionID, "error", stopped(data.error), event);
      },
    };

    // Nothing thrown here may reach opencode: it would take the terminal down.
    try {
      look();
      const unsubscribe = api.data.listen(({ details: event }) => {
        if (disposed || event?.data == null) return;
        try {
          look();
          handlers[event.type]?.(event.data, event);
        } catch {}
      });
      return () => {
        disposed = true;
        try {
          unsubscribe();
        } catch {}
      };
    } catch {
      return () => {};
    }
  },
};
