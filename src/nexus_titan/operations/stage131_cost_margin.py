"""Conservative user-supplied cost/margin estimates; not official NSE/broker margin."""
from dataclasses import dataclass
from decimal import Context,Decimal,InvalidOperation,ROUND_UP,localcontext

@dataclass(frozen=True)
class CostEstimate:
    notional: Decimal
    estimated_total_cost: Decimal
    margin_required: Decimal
    sufficient_capital: bool
    research_only: bool = True
    live_trading_enabled: bool = False

def _money(x: object) -> Decimal:
    if type(x) not in (str,int,float,Decimal):
        raise ValueError('INVALID_AMOUNT')
    if type(x) is int and not 0 <= x <= 10**12:
        raise ValueError('INVALID_AMOUNT')
    if type(x) is str and (len(x)>40 or x.strip()!=x):
        raise ValueError('INVALID_AMOUNT')
    try: d=x if type(x) is Decimal else Decimal(str(x))
    except (InvalidOperation,TypeError,ValueError): raise ValueError('INVALID_AMOUNT') from None
    if (not d.is_finite() or not 0<=d<=Decimal('1e12')
            or d.as_tuple().exponent < -8 or len(d.as_tuple().digits)>21):
        raise ValueError('INVALID_AMOUNT')
    return d

def estimate_cost_margin(*, premium: object, quantity: int, capital: object, brokerage: object, other_fees: object, slippage_per_unit: object, margin_requirement: object) -> CostEstimate:
    if type(quantity) is not int or not 1<=quantity<=1_000_000: raise ValueError('INVALID_QUANTITY')
    p,c,b,f,s,m=map(_money,(premium,capital,brokerage,other_fees,slippage_per_unit,margin_requirement))
    if p<=0: raise ValueError('INVALID_PREMIUM')
    # Bounded input makes these products and sums exact at 40 digits.
    with localcontext(Context(prec=40)):
        notional=p*quantity
        costs=(b+f+s*quantity).quantize(Decimal('0.01'),rounding=ROUND_UP)
        required=m+costs
    # A zero declared margin is not evidence of funded exposure.
    return CostEstimate(notional,costs,required,m>0 and c>=required)
