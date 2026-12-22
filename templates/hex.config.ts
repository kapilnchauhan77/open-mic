import { defineHexConfig } from "@hex/commands"
import { execFile } from "node:child_process"
import { promisify } from "node:util"

const run = promisify(execFile)

// Open Mic dictation cleanup. Written by Open Mic's install.sh.
// Normal path: the local Open Mic service, which always answers within about 2.5 s.
// If it does not: the same rules in a new process, without a model.
// When this throws, Hex pastes the words as transcribed.
const SERVICE = __SERVICE__
const TOKEN = __TOKEN__ // must match cleanup-token
const RULES_FILE = __RULES_FILE__

const SERVICE_LIMIT = 3500 // more than LONGEST_WAIT_S in open-mic-server.py
const RULES_LIMIT = 3000
const TIMEOUT = 9000 // Hex's limit for the whole transform, more than the two together
const NOTICE_EVERY = 10 * 60 * 1000
let lastNotice = 0 // Hex keeps the loaded config between dictations

const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms))

// An empty answer is fine here: the service sends one when nothing should be pasted.
async function viaService(text: string): Promise<string> {
  const response = await fetch(SERVICE, {
    method: "POST",
    headers: { authorization: `Bearer ${TOKEN}` },
    body: text,
    signal: AbortSignal.timeout(SERVICE_LIMIT),
  })
  if (response.status !== 200) throw new Error(`the service answered ${response.status}`)
  // Greedy, because the dictation itself may name the tags. A block that ends and
  // starts again is not something the service sends.
  const inside = /^<final>([\s\S]*)<\/final>$/.exec((await response.text()).trim())?.[1]
  if (inside === undefined || /<\/final>[\s\S]*<final>/.test(inside)) {
    throw new Error("the service sent no single <final> block")
  }
  return inside.trim()
}

async function viaRules(text: string): Promise<string> {
  try {
    const { stdout } = await run("/usr/bin/python3", [RULES_FILE], { input: text, timeout: RULES_LIMIT })
    const ruled = JSON.parse(stdout)
    // Text that needs judgment may come back empty by mistake, so then nothing is lost.
    if (typeof ruled.text === "string") return ruled.text.trim() || !ruled.flags.length ? ruled.text : text
  } catch {
    // The reason may quote the dictation, and Hex logs what is thrown.
  }
  throw new Error("neither the Open Mic service nor the local rules answered")
}

// One macOS notification, at most every 10 minutes. It resolves when it is shown.
function tellServiceIsDown(): Promise<unknown> {
  if (lastNotice && Date.now() - lastNotice < NOTICE_EVERY) return Promise.resolve()
  lastNotice = Date.now()
  const message = "The Open Mic service is not working, so dictations get only basic cleanup. If this continues, run install.sh again."
  return new Promise((resolve) => {
    execFile("/usr/bin/osascript", ["-e", `display notification "${message}" with title "Open Mic"`], { timeout: 5000 }, resolve)
  })
}

export default defineHexConfig({
  transformations: {
    "open-mic": {
      name: "Open Mic cleanup",
      description: "Fix misheard words, fillers, grammar and flow; apply spoken edits and lists",
      timeout: TIMEOUT,
      transform: async (text) => {
        if (!text.trim()) return text
        try {
          return await viaService(text)
        } catch (error: any) {
          console.log(`Open Mic service unavailable: ${error}`)
          const told = tellServiceIsDown()
          try {
            return await viaRules(text)
          } finally {
            // Hex ends every program when the transform does, so give the notice a moment.
            await Promise.race([told, wait(1000)])
          }
        }
      },
    },
  },
})
