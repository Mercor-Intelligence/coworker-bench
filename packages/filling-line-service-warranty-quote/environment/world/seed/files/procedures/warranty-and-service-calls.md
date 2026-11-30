# Service calls and warranty

1. Every customer fault report is opened as a call and logged in `service/calls-2026.csv` with the
   machine, the part reported and the time received.

2. The warranty position given to a customer on a Teixeira or Krause part is the position under the
   supply agreement with that supplier (see `contracts/register.csv`). The term runs from the
   commissioning date in `service/installed-base.csv`.

3. A part under warranty ships from stock at no charge. The supplier claim is raised by the service
   manager after the part has shipped.

4. A chargeable repair is quoted from `pricing/parts-and-labour-2026.csv`: part, site labour at the
   listed hourly rate, travel from Columbus, freight. Quotes are net 30 and the part ships on receipt of
   the customer's purchase order.

5. A customer with a line down gets the position and the repair arrangement the same day the call is
   received.

6. Technician visits are booked on the calls log with the technician named.
