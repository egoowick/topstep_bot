import asyncio
import os
from dotenv import load_dotenv
from topstep import TopstepClient

load_dotenv()


async def list_accounts():
    username = os.getenv("TOPSTEP_USERNAME")
    api_key = os.getenv("TOPSTEP_API_KEY")

    if not username or not api_key:
        print("Missing TOPSTEP_USERNAME or TOPSTEP_API_KEY in .env")
        return

    print(f"Connecting as {username}...")
    async with await TopstepClient.create(username=username, api_key=api_key) as client:
        accounts = await client.accounts.search()
        if not accounts:
            print("No accounts found.")
            return

        print(f"\n{'='*60}")
        print(f" FOUND {len(accounts)} ACCOUNT(S) ")
        print(f"{'='*60}\n")
        for i, acc in enumerate(accounts):
            print(f"  [{i+1}] {acc.name}")
            print(f"      ID:     {acc.id}")
            print(f"      Balance: ${acc.balance:,.2f}")
            print(f"      Currency: {getattr(acc, 'currency', 'USD')}")
            print()

        print("Set TOPSTEP_ACCOUNT_ID in .env to the account ID you want to trade with.")
        print("Set TOPSTEP_SYMBOL in .env to your contract symbol (e.g., CON.F.US.ENQ.H26)")
        print()
        print("Available NQ (Micro E-mini Nasdaq) contracts:")
        contracts = await client.contracts.search("Micro E-mini Nasdaq")
        for c in contracts:
            print(f"  {c.id} | {c.description} | Tick: {c.tick_size}")


if __name__ == "__main__":
    asyncio.run(list_accounts())