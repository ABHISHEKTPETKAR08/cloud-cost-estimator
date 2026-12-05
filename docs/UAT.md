# Bill Planner: user acceptance scenarios

Run the site with `uvicorn server.main:app --port 8000` and open http://localhost:8000.
Each scenario lists what the tester does and what they should see. Tick the box when it passes.

The checks were run in Chrome on 4 Dec 2026, in a sandbox with no route to AWS. The page therefore
used saved prices and said so. Repeat scenarios 1, 2 and 9 on a machine with internet access to see live prices.

## 1. First visit from India
- [ ] Set the computer's time zone to India (or open from India) and load the page.
- [ ] Section 1 says you look to be near Kolkata, recommends **Asia Pacific (Mumbai)** and explains that Hyderabad is closer but must be switched on first.
- [ ] Country is India, prices show in **INR**, tax is **18%** with a note about GST.
- [ ] One virtual server (t3.micro, always on, 20 GB disk) is already added and the receipt shows a total within a second or two.

## 2. First visit from the US
- [ ] Time zone America/Chicago: recommended region is **US East (Ohio)**, currency USD, tax 0% with a note about state sales tax.
- [ ] One t3.micro always on for 30 days comes to about $9.

## 3. Describe a small project
- [ ] Add a database, file storage and data sent to users.
- [ ] Set the server to "Working hours (10 h, Mon to Fri)" and choose **3 months**.
- [ ] The period line says 90 days become 4 bills (if the start is mid-month).
- [ ] The itemised bill has one table per calendar month; the server's hours drop to about 200–220 a month; the disk is still billed for every day.
- [ ] Data sent to users under 100 GB a month shows as free in the "Free" column and costs nothing.

## 4. New AWS account
- [ ] Tick "I'll open a new AWS account for this". Credits default to $100.
- [ ] The receipt shows a **Sign-up credits** line, the earliest months drop to zero first, and the footer says what the setup would cost without credits.
- [ ] Credits above 200 are capped at 200.

## 5. Change region
- [ ] In "The same setup in nearby regions", press **Use this region** on another row.
- [ ] The region select, receipt and bill switch to that region.
- [ ] With live prices, the totals differ by region; with saved prices, the note explains every region uses the same saved US East rates.

## 6. Mistakes are explained
- [ ] Set the end date before the start date: the receipt says "The end date is before the start date."
- [ ] Type a server size that doesn't exist (e.g. `t9.giant`): the field says it isn't offered in this region and the receipt explains why it can't price it.
- [ ] Remove every service: the receipt asks you to add one.

## 7. Save, share and print
- [ ] **Download PDF report** on the receipt saves a file named `aws-estimate-<region>-<start>-to-<end>.pdf` to the downloads folder.
- [ ] The PDF shows the same total as the receipt, what was priced, one table per month with every line, nearby regions, price sources and a working "Open this estimate online" link.
- [ ] In INR the PDF shows ₹ and Indian digit grouping (e.g. ₹1,23,456.78).
- [ ] **Copy link to this estimate**, open it in another browser: the same services, dates and total appear, with "This estimate was shared with you" above the PDF button.
- [ ] Change anything in the shared estimate: the note disappears (it's now your own estimate).
- [ ] The link doesn't contain your coordinates (only form choices).
- [ ] **Print** shows only the itemised bill, readable in black and white.
- [ ] **Download as JSON** saves the request and the full quote.

## 8. Phone
- [ ] At 390 px wide the form is one column, and a bar at the bottom always shows the estimated total.
- [ ] Every control can be reached and used with the keyboard alone, with a visible focus ring.

## 9. Prices
- [ ] With internet access, the header says "Live AWS prices" with the date AWS published the files.
- [ ] "Where these prices come from" links to each AWS file used.
- [ ] Without internet, the header says AWS couldn't be reached and shows the saved-price date; **Check again** retries.

## 10. On Vercel
- [ ] The deployed address opens the page over https, with fonts and styles loaded.
- [ ] The header says "Live AWS prices" (Vercel can reach AWS, unlike the test sandbox).
- [ ] Download PDF report works on the deployed site, on a desktop browser and on a phone.
- [ ] A second estimate a minute later is faster than the first (prices cached by the running function).

## Accepted by

| Name | Role | Date | Result |
|---|---|---|---|
| | | | |
