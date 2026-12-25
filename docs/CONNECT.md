# Connect school, calendar, ads and Claude Code

Everything here is optional and off until you set it up. Links, passwords and tokens go into Windows Credential Manager, never into Molly's files.

## eDimension

Uses eDimension's own calendar link, so Molly never has your school password.

1. In eDimension, open **Calendar**, then its settings, and choose the option to share or get an external calendar link.
2. In Molly, open **School > eDimension > Connect** and paste the link.

It covers graded work with due dates. Announcements aren't in it; they come through school email. eDimension can take up to a day to add something new. If your version has no such link, Molly can't read eDimension.

## School email

Molly reads the last two weeks of mail from your school. She never sends, moves or marks anything.

**Microsoft 365** (most schools): Molly reads it through **Outlook (classic)**. The new Outlook can't be read by other programs.

1. Open **Outlook (classic)** from the Start menu and add your school account.
2. In Molly, open **School > School email > Connect**, choose Outlook (classic) and enter your school address.

**Gmail and others:** choose "Straight from the mail server" and enter an app password.

## MyPortal

Molly can't sign in to MyPortal, because it has no public way for other apps to do that. If it lets you export your timetable, add that link or `.ics` file under **School > MyPortal timetable**. A file doesn't update itself.

## Google Calendar

**To read events:** in Google Calendar on the web, open **Settings**, pick your calendar and copy **Secret address in iCal format**. Paste it under **School > Google Calendar > Connect**.

**To add and move events as well**, you need your own free Google Cloud project:

1. At [console.cloud.google.com](https://console.cloud.google.com), create a project and turn on the **Google Calendar API**.
2. Set up the consent screen for external users, and add yourself as a test user.
3. Create an OAuth client of type **Desktop app** and download its JSON file.
4. In Molly, choose **School > Google Calendar > Sign in to Google** and pick that file.

While Google lists the project as "Testing", you have to sign in again every 7 days.

## Meta ads

**Without any sign-in:** export a report from Ads Manager as CSV, with a daily breakdown, and choose it on the **Business** page.

**With live figures:** you need your own Meta app and a token with the `ads_read` permission. The steps are on the Business page. To let Molly ask to change budgets, the token also needs `ads_management`, and you have to tick the box. Entering a new token turns that off again.

## Sales spreadsheet

Choose an `.xlsx` or `.csv` file on the **Business** page and check the columns Molly guessed. She never writes to it, and reads it again when you save it.

## Claude Code

Tick the boxes on the **Claude** page, or say "connect Claude Code". Starting sessions needs [Claude Code](https://claude.com/claude-code) signed in with your Claude plan.

**Claude.ai chats:** Claude.ai has no way for other apps to read them. In Claude.ai, use **Settings > Privacy > Export data**, then add the ZIP on the Claude page. You can search it together with your sessions.

## Disconnecting

Each connection has a Disconnect button. It deletes the stored sign-in and everything that came from it. Tasks made from assignments stay.
