/** What users read about each tool. A tool without an entry still works: its own name and arguments are shown. */
type Text = {
  /** While it runs. `null` hides the step. */
  step: string | null;
  /** On the approval card. */
  title?: string;
  approve?: string;
  args?: Record<string, string>;
  /** What approving means, in place of the general warning. */
  note?: string;
};

const TOOLS: Record<string, Text> = {
  get_profile: { step: "Reading your profile" },
  get_balances: { step: "Checking your balances" },
  get_cards: { step: "Reading your cards", title: "Look at your cards", approve: "Allow", note: "The assistant wants to read the type, last four digits, status and limits of your cards. The full number is never shared." },
  list_transactions: { step: "Looking through your transactions" },
  get_spending_summary: { step: "Adding up your spending" },
  freeze_card: { step: "Changing your card", title: "Freeze or unfreeze a card", approve: "Confirm", args: { last_four: "Card ending in", frozen: "Freeze" }, note: "It takes effect at once. You can change it back at any time." },
  transfer_money: { step: "Preparing the transfer" },
  check_transfer: { step: "Checking balance and limits" },
  send_money: { step: "Sending the money", title: "Send money", approve: "Send", args: { to: "To", amount: "Amount", currency: "Currency", note: "Note", reference: "Reference" }, note: "The money leaves your wallet at once. This cannot be undone." },
  spending_report: { step: "Writing your spending report" },
  save_result: { step: "Saving the file" },
  hello_world: { step: "Greeting" },
  send_message: { step: "Preparing the message", title: "Send a message", approve: "Send the message", args: { to: "To", text: "Message" } },
  search_knowledge: { step: "Searching the knowledge base" },
  ask_user: { step: "Preparing a question for you" },
  web_search: { step: "Searching the web" },
  fetch_page: { step: "Reading a page" },
  save_memory: { step: "Noting your preference" },
  save_episode: { step: "Noting how this ended" },
  save_procedure: { step: "Noting how you want this done" },
  forget_memory: { step: "Forgetting a note" },
  search_conversations: { step: "Searching your earlier conversations" },
  read_conversation: { step: "Reading an earlier conversation" },
  // built into the agent
  task: { step: null }, // handing work to a subagent means nothing to a user
  write_plan: { step: "Planning" },
  load_capability: { step: null }, // reading a skill
  read_skill_file: { step: null },
  run_command: { step: "Running a command", title: "Run a command", approve: "Run the command", args: { command: "Command" } },
  run_code: { step: "Calculating" },
  run_javascript: { step: "Calculating" },
  write_file: { step: "Writing a file", title: "Write a file", approve: "Write the file", args: { path: "File", content: "Content" } },
  edit_file: { step: "Editing a file", title: "Edit a file", approve: "Change the file", args: { path: "File", old_text: "Old text", new_text: "New text", replacements: "Changes" } },
};
for (const name of ["list_directory", "read_file", "find_files", "search_files", "file_info"]) TOOLS[name] = { step: "Looking at files" };
for (const name of ["add_task", "update_task_status", "update_task_statuses", "remove_task", "read_plan"]) TOOLS[name] = { step: "Updating the plan" };

export const stepLabel = (tool: string): string | null => (tool in TOOLS ? TOOLS[tool]!.step : "Looking something up");

const show = (v: unknown) => (typeof v === "string" ? v : typeof v === "boolean" ? (v ? "Yes" : "No") : v === null || v === undefined ? "" : JSON.stringify(v));
const readable = (name: string) => name.replaceAll("_", " ").replace(/^./, (c) => c.toUpperCase());

/** Every argument the tool will receive is shown, also ones this page has no words for. */
export function describe(tool: string, args: Record<string, unknown>): { title: string; approve: string; rows: [string, string][]; note?: string } {
  const text = TOOLS[tool];
  const known = Object.keys(text?.args ?? {});
  const order = (name: string) => (known.includes(name) ? known.indexOf(name) : known.length);
  return {
    title: text?.title ?? readable(tool),
    approve: text?.approve ?? "Approve",
    note: text?.note,
    rows: Object.keys(args)
      .filter((k) => show(args[k]))
      .sort((a, b) => order(a) - order(b))
      .map((k) => [text?.args?.[k] ?? readable(k), show(args[k])]),
  };
}
