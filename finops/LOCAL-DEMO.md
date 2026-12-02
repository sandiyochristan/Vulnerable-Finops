# FinOps local demonstration

This package runs the synthetic finance interface and API on **your own computer**. It is not an AWS deployment or the complete enterprise application. All identities are forgeable demo identities. Never expose it to a network or use real financial data or credentials.

1. Install Python 3.10 or newer on your computer.
2. Extract the ZIP and open a terminal in the extracted folder containing the `finops` directory.
3. Install dependencies and run the application:

```sh
python -m pip install -r finops/backend/requirements.txt
python finops/local_app.py
```

On Windows, use `py` instead of `python` if needed. Leave the terminal running and open http://127.0.0.1:8000 in a browser **on the same computer**. Choose `alice` to create a synthetic payment or invoice, `bob` and `carol` to approve payments, and `dave` to simulate execution. The application never sends a real payment.

Press Ctrl-C in the terminal to stop. The default SQLite file is `finops/backend/finops.db` in the extracted directory; delete it and its WAL/SHM files after stopping if you want to reset the demo. The deliberately insecure stale-approval lab flag is off unless explicitly set in the process environment. Do not use this package for actual finance work.
