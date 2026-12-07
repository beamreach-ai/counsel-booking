# Before you put Counsel Booking on your website

A checklist for a law firm. It covers your decisions and your server as much as this software.
It is not legal advice: where a rule decides the answer, the rule is linked and you (or your bar's ethics line) decide.

The automated checks are on the admin **Checks** page, or in a terminal:

    python -m counsel_booking check                                  # without Docker
    docker compose exec booking python -m counsel_booking check      # with Docker

## 1. Decide first

| # | Decide | Why it matters | Done when |
|---|---|---|---|
| 1 | **What the booking form asks.** As little as you need to decide whether you can meet: name, email, the names of the other people involved, and the kind of matter. | Someone who books a consultation can be a prospective client. Comment [4] to Rule 1.18 ([North Carolina's version](https://www.ncbar.gov/for-lawyers/ethics/rules-of-professional-conduct/rule-118-duties-to-prospective-client/), which follows the ABA Model Rule) says a lawyer should limit the first contact to the information reasonably needed to decide whether to take the matter. Details you collect can later stop you from acting for the other side. | Each question on each event type has a reason you can say in one sentence. No free-text "tell us about your case" box on a first consultation. |
| 2 | **The notice above the questions.** | The comments to Rule 1.18 tie a firm's duties to whether it invited the information and how clearly it warned the person. A disclaimer is not a shield: North Carolina's [RPC 244](https://www.ncbar.gov/for-lawyers/ethics-and-governing-rules/ethics-opinions/opinions/rpc-244/) held a signed intake disclaimer did not let a lawyer later act for the opposing spouse. | Settings → notice text read by an attorney and approved for your state. |
| 3 | **Hold or instant, per event type.** | A hold means the time is reserved but nothing is in the calendar and no Meet link exists until someone runs a conflict check and confirms. Instant suits existing clients only. | First consultations use **hold**. |
| 4 | **Who confirms requests, and how fast.** | A held request blocks the time. If nobody confirms, it is declined automatically when its time passes, and the client has waited for nothing. | A named person, and a target (for example the same working day). Settings → the firm's notification address reaches that person. |
| 5 | **The decline message.** | It goes to someone you may not be able to act for, often because of a conflict. It should not say why. | Settings → decline message approved. |
| 6 | **How long you keep things.** | Answers to declined requests are still information from a prospective client. Defaults: answers to declined requests wiped after 30 days, all bookings deleted after 12 months. | Settings → retention matches your retention policy, and the policy says so. |
| 7 | **Whether the webhook is used, and where it goes.** | The webhook carries the answers and other-party names. The calendar and emails do not. | Either no webhook, or one pointed at your case-management system or your own automation, with a secret set. |

## 2. Set up the server

| # | Do | Why | Check |
|---|---|---|---|
| 1 | Run it on a machine the firm controls, with disk encryption, updates on, and backups of the data folder (encrypted). | The SQLite file holds every request and its answers. A backup is a second copy of all of it. | You know where the backup is and how long it keeps deleted files. |
| 2 | Expose the public port only, through a tunnel or proxy. Never the admin port. | The admin pages have no logins: they rely on being reachable only from the server itself. | **Checks** → "Admin pages are not on the public address" passes. From another network, `https://book.example.com/settings` returns 404. |
| 3 | Reach the admin pages through an SSH tunnel (see README). | Opening port 8741 to the office network makes it reachable by anyone on that network. | `ssh -L 8741:127.0.0.1:8741 …` works; nothing else does. |
| 4 | Keep the two key files (`secret.key`, `token.key`) with the data and out of git and shared drives. | They decrypt the calendar connection and the mail password, and sign the clients' manage links. | `ls -l` shows them readable by the service account only. |
| 5 | Turn on Cloudflare Turnstile if the form gets spam. | The hidden field and rate limits stop most bots, not all. | Settings → Turnstile keys set; a test booking still works. |

## 3. Connect the calendar and mail

| # | Do | Why | Check |
|---|---|---|---|
| 1 | Create your own Google OAuth client (README, step 3), user type **Internal** if you have Google Workspace. | The connection is then your firm's own, and does not expire every 7 days. | **Hosts** → each host shows "Connected"; **Checks** → "Calendar" passes. |
| 2 | Connect the calendar each lawyer actually uses for meetings. | Free times come from that calendar's busy periods. A calendar nobody keeps up to date gives clients times you are not free. | Put a test event in the calendar; the time disappears from the booking page. |
| 3 | Send mail from your own domain with SPF, DKIM and DMARC in place. | Without them, confirmations and invites end up in spam and clients miss meetings. | **Checks** → SPF and DMARC pass; the test email shows `dkim=pass` in its headers. |
| 4 | Send a test booking to an address outside the firm (Gmail and Outlook). | Invites look different in each, and the time zone must be right in both. | The invite shows the right time in the client's zone; moving it updates the same calendar entry. |

## 4. Before you link it from your website

| # | Do | Check |
|---|---|---|
| 1 | Book, move and cancel a test consultation as a client, on a phone. | The client receives the request, confirmation, move and cancellation emails; the firm receives its notifications. |
| 2 | Confirm a request and decline another, as the firm. | Confirm creates the calendar event with a Meet link; decline sends the decline message and nothing reaches the calendar. |
| 3 | Look at the calendar event and the emails. | They show the client's name and a link. No answers, no other-party names. |
| 4 | Look at the **Log**. | Every step above is in it. |
| 5 | Run the tests (`python -m unittest discover -s tests`). | All pass. |

## 5. Once it is live

- Check pending requests every working day.
- After a month, download the CSV and look at what people wrote: if a question invites more than you need, change it.
- Update with `git pull && docker compose up -d --build`, and read the release notes first.
