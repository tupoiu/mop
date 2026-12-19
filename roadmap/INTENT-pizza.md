## Pizza

Goal: I want to have an AI order me pizza. Ross wants veggie volcano. No tomatoes, yes dominos herbs.

We want a good deal, so we save money.

Execute this on a branch.

I should approve the final order, but need to approve no more than twice e2e for one pizza run.

### Details

- I have a single use card to order the pizza with that I can put in the .env file.
- Ross is hungry

## Claude: Decisions

From a Q&A on 2026-12-19. Each entry gives the question asked, your answer word for word, and "Claude's reading" where your answer needs interpreting.

### Scope

Question: one-off pizza order tonight, or a reusable food-ordering tool?

> yep

Claude's reading: a one-off for tonight. The order details (store, items, changes) are inputs, not hard-coded, so it can run again later.

### Approval

Question: does the AI pay on its own, pay after you confirm, or stop at checkout for you to pay?

> rewrote the intent

Claude's reading: the rule is the line added above. You approve the final order, with at most 2 approvals end to end per pizza run.

### What to order

Question: is it only Ross's pizza? What size and crust? Anything for you?

> IDK what I want to order yet depends on the deals.

Claude's reading: you choose the basket after seeing the store's deals. That choice is the order approval.

### Tomatoes

Question: does "no tomatoes" mean the tomato topping only, or the tomato sauce base as well? Claude guessed the topping only.

> You can guess for Ross and you successfully did.

Claude's reading: remove the fresh-tomato topping and keep the tomato sauce. Add the Domino's Herbs topping.

### Good deal and price cap

Question: (a) the lowest total for exactly this order, (b) the best value even if it adds items, or (c) anything under a cap? What is the most it may spend?

> hard cap of £50 (WE SHOULD NOT HIT THIS), (a) is sensible, but don't yak shave. Remember Ross is hungry.

Claude's reading: the lowest total. The code refuses any total over £50. Deal-hunting stays quick.

### Delivery and contact details

Question: delivery or collection? Where do the address and contact details go?

> Delivery, yep, address/email in env. I think we shouldn't need phone?

Claude's reading: delivery. Address and email go in `.env`, never in code. Phone is still undecided (see Still open).

### Card

Question: what card is it, and does it trigger 3-D Secure (approval in a banking app)?

> It's a revolut disposable card

Claude's reading: a Revolut disposable virtual card. Expect a 3-D Secure approval in the Revolut app.

### Waiting for 3-D Secure, and crash recovery

Question: may the run pause while you approve the payment on your phone?

> Yep waiting is sensible, but make sure not to store in memory state, persist it so if the script crashes, we know where we got to. Shoutout Ludo.

Claude's reading: the run waits for the Revolut approval. Progress goes to a file after each step, not just into memory, so a crash shows where it got to. After a crash it never pays again without first checking whether the order went through.

### Where the code lives

Question: `/workspace` is not a git repo. Where should the branch live?

> In a worktree with a project.

Claude's reading: a project repo with the work on a branch in a separate git worktree. You are making the branch yourself.

### Domino's account

Question: guest checkout, or log in to your Domino's account?

> yep

Claude's reading: guest checkout, no Domino's login.

### Getting a UK IP

Background: dominos.co.uk blocks the dev container by location (it connects from Germany). The order has to come from a UK IP. Options offered: Claude in Chrome, a UK VPN/proxy, phoning the store, or your own machine.

> I tried claude in chrome before it didn't work. I can give you the kubeconfig to Ross' machine. We're going to push the branch and then use my local machine which is on a UK IP.

Claude's reading: the order runs on your local machine (UK IP), from a pushed branch. Ross's machine, via kubeconfig, is an alternative you raised. Claude in Chrome is ruled out.

### Facts found

- dominos.co.uk returns `403 "Dominos Not Available In Your Location"` (Akamai) to the dev container, whose exit IP is in Germany. No live menu, price or deal data was seen.
- The UK name is "Vegi Volcano". Fresh tomatoes are a topping, separate from the tomato sauce. "Domino's Herbs" is an ordinary topping. Speciality pizzas allow up to 2 free topping swaps. This comes from a Domino's blog, read through search results, and is unverified.
- Guest checkout exists. Store delivery minimums are roughly £15.
- `pizza-proto/` holds a dry-run prototype. It never checks out. Its prices and deals are unverified placeholders.

### Still open

- Approvals: is it "(1) pick a basket from 2–3 deal options, (2) approve 3-D Secure in Revolut", with no other prompts during the run?
- Phone: should `PHONE` go in `.env`? Domino's checkout probably asks for one (unverified).
- Repo: where is the project, and where does the branch get pushed?
- Saved progress: what does the file record (store, basket options, choice, basket, payment submitted, order number)? Is the rule "never pay again if payment was submitted but no order number was recorded"?
- Deal-hunting: only the deals listed on the store's page, plus at most 2–3 well-known codes?
- Machine: does the order run on your machine or on Ross's?
- Driver: is it a standalone script (Python + visible Playwright browser) or Claude Code running locally?
