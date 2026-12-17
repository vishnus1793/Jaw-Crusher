# Backend: AWS Lambda + DynamoDB

    PLC -> plant PC (../gateway.py) --+
    Camera -> AI (../ai_agent.py) ----+--HTTPS--> Lambda URL --> DynamoDB
                                              ^
                                      phone apps (pala users)

## Deploy (AWS CloudShell)
1. AWS console-la region **Sydney (ap-southeast-2)**, keezha illa mela irukkura `>_` CloudShell open pannunga.
2. Run:

       git clone https://github.com/ADhanaseelan/jaw-ai-app.git
       bash jaw-ai-app/backend/lambda/deploy.sh

3. `admin`, `operator` ku pudhu password ketkum (screen-la theriyaadhu).
4. Kadaisila `https://....lambda-url.ap-southeast-2.on.aws` address varum.

## App
PC-la project root `.env.local`: `VITE_API_URL=<address>` > `npm run sync` > Android Studio run.

## Settings (Lambda > jaw-ai > Configuration > Environment variables)
| Name | Artham |
|---|---|
| SOURCE | `sim` = test values, `push` = real PLC |
| EXTRA_USERS | innum users: `ravi:password8,kumar:password8` |
| INGEST_KEY | plant PC-la `.env`-la idhe key |

## Real data
`SOURCE=push` pannunga. Plant PC `backend/.env`: `SERVER_URL`, `INGEST_KEY`, `MODBUS_HOST` > `python gateway.py`. Camera: `python ai_agent.py`.

## Selavu
Lambda-la maasam 10 lakh request free. Phone app screen-la irukkum bodhu mattum ketkum (5 sec). Plant PC 24 mani neram anuppinaa (PLC + camera) free limit-a thaandum; adhu + DynamoDB credit-la irundhu konjam pogum. Billing > Budgets-la alert podunga.

## Code update
CloudShell-la `cd jaw-ai-app && git pull && bash backend/lambda/deploy.sh`

Test (AWS thevai illa): `python test_lambda.py`

**Gavanam:** Lambda-la WebSocket illa; indha version polling mattum. Latest design (WebSocket) EC2-la: [../deploy/README.md](../deploy/README.md). `pc_sender.py` Lambda-oda work aagaadhu.
