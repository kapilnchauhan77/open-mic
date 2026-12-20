import { defineHexConfig } from "@hex/commands"
import { execFile } from "node:child_process"
import { promisify } from "node:util"

const run = promisify(execFile)

// Open Mic dictation cleanup. Written by Open Mic's install.sh.
// Fast path: the local Open Mic service (instant rules, then a warm Claude Haiku).
// Fallback: start claude for this one dictation (about 2.4 s).
const SERVICE = __SERVICE__
const TOKEN = __TOKEN__ // must match cleanup-token
const CLAUDE = __CLAUDE__
const PROMPT_FILE = __PROMPT_FILE__

async function viaService(text: string): Promise<string> {
  const response = await fetch(SERVICE, {
    method: "POST",
    headers: { authorization: `Bearer ${TOKEN}` },
    body: text,
    signal: AbortSignal.timeout(8000),
  })
  if (!response.ok) throw new Error(`Open Mic service answered ${response.status}`)
  return response.text()
}

async function viaCli(text: string): Promise<string> {
  const { stdout } = await run(
    CLAUDE,
    [
      "-p",
      "--model", "haiku",
      "--effort", "low",
      "--system-prompt-file", PROMPT_FILE,
      "--setting-sources", "",
      "--strict-mcp-config",
      "--tools", "",
      "--disable-slash-commands",
      "--no-session-persistence",
    ],
    { input: `<transcript>\n${text}\n</transcript>`, timeout: 10000 },
  )
  return stdout
}

export default defineHexConfig({
  transformations: {
    "open-mic": {
      name: "Open Mic cleanup",
      description: "Fix misheard words, fillers, grammar and flow; apply spoken edits and lists",
      timeout: 20000,
      transform: async (text) => {
        if (!text.trim()) return text
        let out: string
        try {
          out = await viaService(text)
        } catch (error) {
          console.log(`Open Mic service unavailable, using claude directly: ${error}`)
          out = await viaCli(text)
        }
        // Paste only the inside of the last <final> block. Without one, throw so
        // Hex pastes the uncleaned text rather than any Claude commentary.
        const blocks = [...out.matchAll(/<final>([\s\S]*?)<\/final>/g)]
        const final = blocks.length ? blocks[blocks.length - 1][1].trim() : ""
        if (!final) throw new Error("Claude returned no <final> block")
        return final
      },
    },
  },
})
