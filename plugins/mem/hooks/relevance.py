"""Deterministic English/Spanish lexical relevance. No model, no network."""
import math,re,unicodedata

STOP=frozenset("""
a about after again all also am an and any are as at be been before but by can could did do does doing done for from get
go had has have he her here him his how i if in into is it its just let like ll make me more most my need no not now of
on one only or other our out over own please re same see she should so some still such than that the their them then
there these they this those to too us use used using ve very want was we were what when where which while who why will
with without would yes you your
al algo ahi ahora ante antes asi aun aunque bien cada como con cual cuando de del desde donde dos el ella ellos en entre
era eran es esa ese eso esta estan estar este esto estos estas fue ha hace hacer hace hay hasta la las le les lo los mas
me mi mis muy nada ni nos o otra otro para pero poder por porque pues que quien se sea ser si sin sobre solo son su sus
tal tambien te tenemos tener tengo tiene todo toda todos todas tu tus un una uno unos usa usar uso usamos va vamos voy y ya yo
ok okay dale listo gracias thanks thank perfecto genial hola hello reply continue continua segui
src lib app index ts tsx js jsx mjs css json md py
""".split())

# Wording that states a durable choice. Ranking hint only: never evidence of authorization.
DECISION=re.compile(r"(?i)\b(?:we(?:'ll| will| should)? (?:use|keep|go with|never|always|don't|won't)|we(?:'ve)? (?:decided|agreed|chose)|"
    r"let'?s (?:use|go with|keep|not)|(?:always|never) \w+|from now on|don'?t (?:use|add|ever)|instead of|prefer|decided|decision|"
    r"decidi(?:mos|do)?|decisi[oó]n|acordamos|quedamos en|vamos a usar|usemos|usamos|siempre|nunca|jam[aá]s|prefiero|preferimos|"
    r"no (?:usemos|uses|usamos|usar|quiero|queremos)|en vez de|en lugar de|de ahora en m[aá]s|a partir de ahora)\b")

def stem(w):
    if len(w)>4 and w.endswith("ies"):w=w[:-3]+"y"
    elif len(w)>3 and w.endswith("s") and not w.endswith("ss"):w=w[:-1]
    for end in ("ing","ed"):
        if len(w)>len(end)+3 and w.endswith(end):w=w[:-len(end)];break
    if len(w)>4 and w[-1] in "aeo":w=w[:-1]
    return w

def tokens(s):
    s=re.sub(r"([a-z0-9])([A-Z])",r"\1 \2",str(s or ""))
    s=unicodedata.normalize("NFKD",s).encode("ascii","ignore").decode().lower()
    return [stem(w) for w in re.findall(r"[a-z0-9]{2,}",s) if w not in STOP and not (w.isdigit() and len(w)<3)]

def rank(query,docs,df,total,strict=True,share=None):
    """docs: (item, token iterable, weight). Returns [(score,item)] best first.

    strict also demands evidence beyond one common word: two shared terms, or one
    that is rare here (with `share`: one carrying that fraction of the query's weight);
    and drops hits far below the best one.
    """
    q=set(tokens(query))
    idf=lambda t:math.log(1+total/max(1,df.get(t,1)))
    whole=sum(map(idf,q))
    rare=max(2,total*.05)
    hits=[]
    for item,toks,weight in docs:
        toks=set(toks);shared=q&toks
        if not shared:continue
        value=sum(map(idf,shared))
        if strict and len(shared)<2 and (value<share*whole if share else df.get(next(iter(shared)),1)>rare):continue
        hits.append((weight*value/math.sqrt(1+len(toks)/20),item))
    hits.sort(key=lambda h:h[0],reverse=True)
    if strict and hits:hits=[h for h in hits if h[0]>=.35*hits[0][0]]
    return hits

def fit(items,budget,render):
    """Whole items only: never cut one in the middle."""
    kept=[]
    for item in items:
        if len(render(kept+[item]))>budget:break
        kept.append(item)
    return render(kept) if kept else ""
