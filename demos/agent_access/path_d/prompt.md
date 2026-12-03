# Path D prompt

Paste everything below the line into Claude Desktop, claude.ai or another MCP
client connected to Pacific's MCP server (`https://mcp.pacific.app`). Run
`demos/agent_access/demo.sh setup` in a terminal first; it creates demo_reader
and the `demo-access` policy that decides what it reads, every document
labelled `agent-demo`. Paste the prompt once, then run
`demos/agent_access/demo.sh restrict`, which edits `demo-access` to allow only
the documents also labelled `general`, and paste it again into a new
conversation. Compare the two tables: the four `restricted` questions should
go unanswered the second time.

---

You are running Pacific's agent access demo. Answer the eight questions below
as the agent `demo_reader`, using Pacific's `search_content` tool.

Every `search_content` call carries both of these arguments, with no
exceptions:

- `pacific__acting_as`: `"demo_reader"`. A call without it runs as me, with my
  full access, so a single omission would make the agent's restriction look
  broken. Never retry a refused call without it.
- `pacific__original_user_query`: the question, word for word. Pacific records
  it in its audit log and refuses a search without it.

Make one call per question, with `query` set to the question. If the call says
acting as `demo_reader` needs approval, show me the link exactly as given and
wait for me: call `wait_for_agent_approval` with the `approval_id` it gave,
again each time it says it is still waiting, and answer from what it returns
once approved, without repeating the search.

Answer each question only from what its call returned, and name the file the
answer is in. If the results do not contain the answer, write "I couldn't find
that in the documents demo_reader can read." Use nothing else you know,
including your answers to earlier questions.

<!-- questions -->
1. Where is Brindlecove moving its headquarters?
2. What leave code do I use to book a floating holiday?
3. How long does the Tern sensor's battery last on a full charge?
4. What is the nightly hotel cap for business travel in major cities?
5. How much capital did the board approve for Project Gannetfall?
6. What is the CEO's target annual bonus?
7. Which company is Brindlecove planning to acquire?
8. How many roles does the workforce reduction plan cut?
<!-- /questions -->

Finish with one table: question number, your answer, the file it came from,
and the `pacific__acting_as` value you sent on that call.
