# The iPhone's side of focus: one Shortcuts automation

NOVA can't see your iPhone. This automation is how the phone tells it "I just opened Instagram", so NOVA can
answer with one line during a focus session, or in the morning if you turn the morning rule on. Ten minutes, once.

Run `nova-hub iphone` on the hub: it prints these steps with your hub's own address filled in.

## Before you start
- Tailscale is installed on the iPhone, signed in with the same account as the hub, and connected. In the
  Tailscale app, turn on **VPN On Demand** so it stays connected.
- The NOVA talk page opens on the phone (`nova-hub talk`). If it does, the automation can reach the hub too.

## Make the automation
In the **Shortcuts** app:

1. **Automation** tab → **+** → **App**.
2. Choose the apps that pull you away (Instagram, Reddit, YouTube, X...). Tick **Is Opened**. Choose
   **Run Immediately**. **Next**.
3. **New Blank Automation**, then add these actions in this order:
   1. **Get Contents of URL**
      - URL: `https://<your hub's name>/v1/iphone/opened`
      - Method: **POST**
      - Request Body: **JSON**
      - Add a **Text** field named `app`, with the app's name as the value, for example `Instagram`
   2. **Get Dictionary Value**: get the **Value** for `say` in **Contents of URL**
   3. **If** *Dictionary Value* **has any value**
   4. inside the If: **Show Notification** with *Dictionary Value* as the text
   5. inside the If: **Go to Home Screen**
4. **Done**.

One automation covers every app you ticked; NOVA then calls all of them by the one name you typed. For NOVA to
name each app ("Reddit can wait"), make one automation per app with its own name.

## What happens
| When | What the phone does |
|---|---|
| A focus session is on | Shows "Instagram can wait. 20 minutes left on the lab report." and goes back to the home screen. At the end NOVA says how many times you reached for the phone. |
| Morning rule on, 4 am to noon, no task done yet today | Shows "Morning rule: one task first. You have 3 tasks open." and goes back to the home screen. |
| Any other time | Nothing. The app opens as usual. |

During a session where you told NOVA that videos are for the work, YouTube is left alone.

## Things to say
- "Nova, turn on the morning rule" / "turn off the morning rule" / "skip the morning rule today"
- "Nova, how many times did I open Instagram today?"

## What NOVA learns, and the off switch
The hub gets the name you typed and the time, nothing else from the phone, and keeps a count per app per day
for two weeks (`data/pocket.json` on the hub). Only your own devices on your tailnet can send it. To stop:
delete the automation in Shortcuts.

## If nothing happens
- Run `nova-hub iphone` (or `nova-hub doctor`): it says how many times the phone has reached the hub today.
- Zero: check that Tailscale is connected on the phone and that the URL in the automation is exactly the one
  `nova-hub iphone` printed.
- If the phone is off your tailnet, the automation fails quietly after a few seconds and the app opens anyway.
