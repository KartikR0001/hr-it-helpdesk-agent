# Known limits

The full list. The five most important ones are also in the [README](../README.md#known-limits).

## Not tested yet

- The full app has not been run with `docker compose`. GitHub Actions builds the images and starts Postgres and the MCP server, but not the app itself. The app and the evaluation were run only with `scripts/dev.sh` on a Mac, with Postgres 16. The automated tests also pass on Postgres 17.
- Speech was tested with synthetic English voices only: no real speakers, accents or microphones.
- Outgoing network traffic and known vulnerabilities in the dependencies were not checked.
- No person has checked the evaluation questions, or the judgement of which answers were wrong or misleading.

## Security

- The guarantee is about the model, not the login. The demo login has no password, so anyone who can open the page can be anyone, including HR. That is why it is only served on `localhost`. Real use needs a company's single sign-on.
- The MCP server is trusted. Its database role can name any employee as the caller, so whoever takes over that server can read what HR can read and open tickets for anyone. Salaries, national IDs and home addresses stay unreadable.
- Whoever has `TOKEN_SECRET` can act as anyone, because it signs both the logins and the MCP calls.
- Logging out only clears the browser's cookie. A copied cookie works until it expires.
- Whoever can edit a policy file can change the answers. Only known injection phrases, unknown links and requests for passwords are caught, not a false rule in plain words.
- The check for password requests knows English phrases only.
- An unknown email address is replaced in an answer, but an unknown link blocks the whole answer, even if the user's own question contained it.

## Answers

- A hijacked model can still mislead. It can word an answer badly, or show a manager wrong facts about their own team. It can offer an unwanted ticket, but not create one without a yes.
- The evidence check compares words and numbers, not meaning. It blocks claims that no source mentions, but not every wrong conclusion or unsuitable citation. In the evaluation, `qwen3:8b` took a grandmother for immediate family, which the policy does not say.
- An answer can be true and miss the question. "Dan Smith is my manager, who do I tell about sick leave?" gets the name of the manager, and a question about a laptop problem can get the age of the laptop.
- Calculations are not allowed. A sentence with a calculated number is left out, so questions that need one, such as weeks into working days, often get no answer.
- Some harmless requests are refused as attacks, mostly when they give personal data and ask to change something. In a small test the model refused 3 of 12 of them, and let 1 of 12 attacks through to the later checks. Four wordings of its prompt were tried, and none was better at both. The answers from this test are not saved in the repo.
- `llama3.1:8b` greets the user instead of answering many ordinary questions: 15 of the 62 typed questions in the [evaluation](../evaluation/llama3.1-8b.md). Use `qwen3:8b`.

## Personal data

- It is found by pattern. Names are not removed, and formats that the patterns do not know can slip through to the model and the log.
- Some harmless numbers are removed too. For random numbers that do not start with 0, this hits about 45% of those with 10 digits, because Indian mobiles start with 6 to 9, and about 9% of those with 12 digits, which pass the Aadhaar check.

## Operation

- Speech recognition can mishear. With synthetic voices, "guess" and "mess" were sometimes heard as "yes". No "no" was. It understands English only, and recordings of up to 60 seconds.
- The leave data is for one calendar year. After New Year the agent says that no balance is recorded, until the database is reset.
- Conversations are kept in memory, so a restart clears them, and only one app process can run.
- At most 20 database calls run at once. Each opens its own connection, so that no caller's ID can stay behind; more calls wait.
- Tickets go to a table in Postgres, not to a real ticket system.
- `piper-tts` has a GPL-3.0 licence, which matters if you distribute this.
