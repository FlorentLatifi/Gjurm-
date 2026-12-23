# Outlet ratings review — 2026-10-25

The perspective, factuality and ownership of the 19 enabled outlets, with what each rating rests on. The ratings themselves live in [`sources.yaml`](../backend/src/gjurme/sources/sources.yaml), each with a short `ratings_note` that the outlet's page shows. This file holds the method and the evidence behind them ([ADR-021](DECISIONS.md#adr-021-outlet-ratings-are-editorial-declared-with-their-basis-unrated-by-default), [ADR-031](DECISIONS.md#adr-031-perspective-in-albanian-language-media-means-closeness-to-the-two-political-camps)).

The review was AI-assisted and commissioned by the operator. It is an editorial judgement about each **outlet**, never about a single article. Outlets and readers can ask for a correction through the contact on the methodology page. **Next review: January 2027**, with at least 60 days of headlines (this one had 5).

## Summary

Added on 2026-11-18: A2 CNN (AL), ATA (AL, state news agency), Monitor (AL), KosovaPress (XK) and Klan Kosova (XK). They were reviewed with 14 days of headlines on 2026-12-03 ([review](#review-2026-12-03-the-five-outlets-added-on-2026-11-18)). Four are center with low confidence. Monitor stays unrated, with too few political headlines. Gazeta Express is enabled again with its October rating.

| Outlet | Country | Perspective | Factuality | Ownership | Confidence |
|---|---|---|---|---|---|
| Telegrafi | XK | center | high | media group (Lluka family) | medium |
| KOHA | XK | center | high | media group (Flaka Surroi) | medium |
| Gazeta Express | XK | center | mixed | media group (Media Works) | low / medium |
| Kallxo | XK | center | high | non-profit (BIRN Kosovo) | high |
| Radio Evropa e Lirë | XK | center | high | international public (RFE/RL) | high |
| Reporteri.net | XK | center | unrated | private (not documented) | low |
| Zëri | XK | center | unrated | private (Blerim Shala) | low |
| Dukagjini | XK | center | unrated | media group (Lluka family) | low |
| Indeksonline | XK | center | mixed | private (Faton Shoshi) | low / medium |
| Lajmi.net | XK | center | unrated | private (not documented) | low |
| Sinjali | XK | center | unrated | private (not documented) | low |
| Hibrid.info | XK | center | very high | non-profit (ADS) | high |
| Ekonomia Online | XK | center | unrated | private (not documented) | low |
| Reporter.al | AL | center | high | non-profit (BIRN Albania) | high |
| Euronews Albania | AL | **lean left** | unrated | private (Inter Media Group) | medium |
| BalkanWeb | AL | **lean right** | unrated | media group (Focus Group) | medium |
| RTSH | AL | **lean left** | unrated | public broadcaster | medium |
| Faktoje.al | AL | center | very high | non-profit | high |
| Portalb.mk | MK | center | high | private | low |
| A2 CNN ¹ | AL | center | unrated | private (Ulaj family, Gener 2) | low |
| KosovaPress ¹ | XK | center | unrated | private (not documented; founder Skender Krasniqi) | low |
| Klan Kosova ¹ | XK | center | unrated | private (KGO Media Investments) | low |
| ATA ¹ | AL | center | unrated | state (Government of Albania) | low |
| Monitor ¹ | AL | unrated | unrated | private (Union Group, Leka family) | — |

¹ Added to the registry on 2026-11-18. Ownership was reviewed on 2026-11-19 ([addendum](#addendum-2026-11-19-five-outlets-added-on-2026-11-18)) and perspective on 2026-12-03, from 14 days of headlines ([review](#review-2026-12-03-the-five-outlets-added-on-2026-11-18)).

**What this means on the site:**
- **Albania:** stories now show a real left/right split, because three of the five Albanian outlets lean one way or the other.
- **Kosovo:** almost every outlet is rated center, so Kosovo stories are mostly grey. No perspective blindspot is shown for now: with 2 outlets leaning left and 1 right, an empty side says little ([ADR-040](DECISIONS.md#adr-040-a-blindspot-needs-enough-outlets-on-the-side-that-missed-the-story)). That is the finding, not a gap. In their news headlines, Kosovo's portals mostly report each party's statements and do not frame them. Where they differ is in what they choose to cover and in their opinion pieces, which headlines alone cannot measure. The January review should add opinion pages.

## Method

### Perspective: closeness to the two political camps

On Ground News, left and right are the US parties. Here the scale measures how close an outlet stands to the two political camps of its country:

| Country | Left | Right |
|---|---|---|
| Kosovo | Vetëvendosje (LVV) | PDK, LDK, AAK |
| Albania | Socialist Party (PS) | Democratic Party (PD) |
| North Macedonia (Albanian-language parties) | — | — |

In Kosovo and in Albania alike, the left party governs in October 2026. "Lean left" therefore currently also means "closer to the government". The scale follows the parties, not the government of the day, so it stays meaningful when governments change.

An outlet leans when at least two of these point the same way:
1. **Ownership and documented ties:** owners or editors who held party office, or a public conflict with one camp.
2. **Framing in its own headlines:** whose claims it states as fact or relays without the other side, and whose words it uses (for example "regime" or "the mother of violence").
3. **Balance:** how much space each camp gets on the same events.

One signal alone is noted in the outlet's rating note but does not move the rating. Zëri's owner is an example.

### The headline sample

All headlines from **21–25 October 2026** (the data then available) that name a party or its leader, taken from GJURMË's public API:

```
GET https://gjurm.vercel.app/api/v1/articles?source=<slug>&days=30&q=<term>&page_size=40
```

The search terms:
- **Kosovo:** `kurti`, `vetevendosje`, `osmani`, `pdk`, `hamza`, `ldk`, `abdixhiku`, `haradinaj`.
- **Albania:** `rama`, `socialist`, `berisha`, `demokrat`, `veliaj`, `balluku`.
- **North Macedonia:** `mickoski`, `vmro`, `bdi`, `ahmeti`, `vlen`.

The sample has 536 headlines. Each one was read and classed as *relays one side*, *frames one side negatively* or *neutral / both sides*. Off-topic matches (footballers named Osmani, Kosovo politicians named Rama) were set aside.

The window was dominated by two events: the PDK leadership crisis in Kosovo, and the student protests and Prime Minister Rama's response in Albania. Five days is short, which is why most Kosovo ratings carry low confidence.

### Factuality

| Rating | Evidence needed |
|---|---|
| very high | IFCN signatory or EFCSN member fact-checker with a published methodology and corrections policy |
| high | Established newsroom with documented editorial standards, and no pattern of upheld complaints on truthfulness or of published false claims |
| mixed | Repeated upheld press-council complaints (truthfulness, privacy, right of reply), or documented publication of false claims |
| low / very low | Frequent false or fabricated content (none of the 19) |
| unrated | No record either way. **Not rating is not a judgement.** |

Sources for complaints:
- Kosovo Press Council (KMShK) decisions.
- The Çohu monitoring of 24 online outlets (2020–21).
- NGO complaints decided by the Council.

### Ownership

From the [Media Ownership Monitor](https://kosovo.mom-gmr.org/) (BIRN / Reporters Without Borders) where it covers the outlet, otherwise from the publisher's own pages and press reports. "Not documented" means no public record was found. Kosovo law requires ownership disclosure only from companies registered with the Independent Media Commission, and many portals are not.

## Evidence per outlet

### Telegrafi (XK): center, high
- **Ownership:** the Lluka family, which also owns RTV Dukagjini ([Wikipedia: RTV Dukagjini](https://en.wikipedia.org/wiki/RTV_Dukagjini), citing the Media Ownership Monitor).
- **Headlines (n=19):** statements by Kurti and by Osmani on the Preševo Valley vote, PDK's leadership crisis reported through its own members, and Haradinaj and Limaj criticising PDK. No partisan framing.
- **Complaints:**
  - No complaint in the 2020–21 Çohu monitoring ([Kallxo](https://kallxo.com/lajm/cohu-prezantoi-raportin-per-monitorimin-e-mediave-online/)).
  - In 2025 the Press Council partly upheld an NGO Aktiv complaint against Telegrafi and four other portals, on truthfulness and the right of reply ([NGO Aktiv](https://ngoaktiv.org/en/news/press-council-of-kosovo-confirms-violation-of-truth-reporting-in-the-case-of-ngo-aktiv/)). One case against a very high output.

### KOHA (XK): center, high
- **Ownership:** Flaka Surroi has led and owned Koha Group (KTV, Koha.net) since 2004, after her brother Veton Surroi left for politics ([Wikipedia](https://en.wikipedia.org/wiki/Flaka_Surroi), [EED](https://democracyendowment.eu/stories/flaka-surroi-and-koha)).
- **Her columns:** often critical of the Kurti government.
- **Headlines (n=33):** Kurti's diplomacy and statements reported straight, and PDK's and LDK's internal disputes reported as news. One commentary headline ("PDK needs a new contract with the citizens, not just a new leader") is opinion about the opposition, not for the government.

### Gazeta Express (XK): center (low confidence), mixed
- **Ownership:** Media Works. The Media Ownership Monitor traces it to Media A.B.C. Holding B.V. (Netherlands) and links it to the ABC group ([MOM](https://kosovo.mom-gmr.org/en/media/detail/outlet/gazeta-express-1/)).
- **Political history:** Berat Buzhala, a former PDK member of parliament (2010–13), was its director and its largest shareholder from 2018 to 2021 ([Wikipedia](https://en.wikipedia.org/wiki/Berat_Buzhala)). That history is not visible in today's headlines.
- **Headlines (n=16):** neutral.
- **Factuality:**
  - 18 complaints in the 2020–21 Çohu monitoring, among the most of any outlet.
  - A Press Council finding that it breached the right of reply in an NGO Aktiv case ([NGO Aktiv](https://ngoaktiv.org/en/news/ngo-aktiv-reaction-to-the-press-council-of-kosovo-decisions-on-its-complaints/)).

### Kallxo (XK): center, high
- **Ownership and funding:** non-profit (BIRN Kosovo, Internews Kosova), donor-funded with published partners.
- **Record:** EU Award for Investigative Journalism 2023 for "The purchase of the Chief Prosecutor" ([Prishtina Insight](https://prishtinainsight.com/birn-wins-eu-award-on-investigative-journalism-for-exposing-corruption/)). Its Krypometri fact-checks every party. Rated high credibility by [Media Bias/Fact Check](https://mediabiasfactcheck.com/kallxo-bias-and-credibility/).
- **Headlines (n=5):** neutral.

### Radio Evropa e Lirë (XK): center, high
- **Ownership:** the Albanian-language service of RFE/RL, funded by the US Congress through the USAGM, with a statutory firewall between the funder and the newsroom ([RFE/RL](https://about.rferl.org/service/kosovo-service/)).
- **Headlines (n=4):** attributed and wire-style ("PDK and LDK at war with themselves").

### Reporteri.net (XK): center (low), unrated
- **Ownership:** no public record found.
- **Headlines (n=27):** Kurti's statements, opposition criticism of the Kurti government ("Ymeri: 947 fewer nurses at the university hospital"), and PDK and LDK internal disputes. Balanced.

### Zëri (XK): center (low), unrated
- **Ownership:** Blerim Shala, journalist and publisher ([Wikipedia: Mass media in Kosovo](https://en.wikipedia.org/wiki/Mass_media_in_Kosovo)).
- **Possible tie:** a [Kallxo biography](https://kallxo.com/uncategorized/blerim-shala/) lists him as an AAK vice-president from 2009. Other profiles describe him later as an adviser to the president. His current role is unclear.
- **Headlines (n=8):** neutral.
- **Rating:** one signal only (ownership), so it stays center, to be re-checked in January.

### Dukagjini (XK): center (low), unrated
- **Ownership:** Ekrem Lluka holds the majority; the Lluka family also owns Telegrafi ([Wikipedia](https://en.wikipedia.org/wiki/RTV_Dukagjini)).
- **Headlines (n=26):**
  - Heavy coverage of the PDK crisis, including "Lladrovci: there are corrupt people inside PDK" and "Hoxha: PDK had Hamza as an administrator, not a leader".
  - One framing favourable to the government: "Kurti told them on 5 October, 17 days later PDK 'understands' the law is urgent".
  - It also carries LDK's criticism of PDK.
  - Not enough for a lean in five days.

### Indeksonline (XK): center (low), mixed
- **Ownership:** Faton Shoshi has owned it since 2012, after the founders Fidan Rama and Besnik Ramadanaj sold it ([MOM](https://kosovo.mom-gmr.org/sq/media/detail/outlet/indeks-online-1/)).
- **Headlines (n=14):** neutral.
- **Factuality:** the most complained-about outlet at the Press Council in 2020–21, with 30 complaints of which 18 (60 %) were upheld, mostly on privacy and truthful reporting ([Çohu, via Kallxo](https://kallxo.com/lajm/cohu-prezantoi-raportin-per-monitorimin-e-mediave-online/)).

### Lajmi.net (XK): center (low), unrated
- **Ownership:** no public record found.
- **Headlines (n=30), both directions:**
  - Government framing: "Kurti had warned PDK on 5 October about the law".
  - Opposition pressure: "Gjini asks Kurti to account: why are we excluded from the strategic dialogue with America?" and "The opposition asks Kurti for concrete steps".

### Sinjali (XK): center (low), unrated
- **Ownership:** no public record found.
- **Headlines (n=12):** statement-based, including "Janina Ymeri asks for an inquiry on energy, criticises Kurti for inaction".

### Hibrid.info (XK): center, very high
- **Ownership:** a programme of the NGO Action for Democratic Society since 2020.
- **Standards:** assessed compliant with the IFCN Code of Principles in 2021 and 2023 ([IFCN](https://mail.ifcncodeofprinciples.poynter.org/application/public/action-for-democratic-society-ads-hibridinfo/7A2CEC62-2BD8-CA25-9261-C2E9E3F6F3B2)) and a verified EFCSN member ([EFCSN](https://members.efcsn.com/application/applicationaction-for-democratic-society-ads-hibrid-info70db)).
- **Headlines (n=5):** debunks of false claims about Kurti and about Rama alike.

### Ekonomia Online (XK): center (low), unrated
- **Ownership:** no public record found.
- **Headlines:** business focus. Political headlines (n=12) are statement-based, from all parties.

### Reporter.al (AL): center, high
- **Ownership:** non-profit (BIRN Albania), donor-funded.
- **Record:** one of the outlets ODIHR monitored in the 2025 elections ([ODIHR](https://odihr.osce.org/odihr/elections/albania/584619)).
- **Headlines:** watchdog reporting on the government, such as "SPAK serves Balluku the final charges for five offences" and "Rama announces repressive measures against protesters". It does not advocate for the opposition. Being critical of those in power is a watchdog's job, not a partisan lean.

### Euronews Albania (AL): lean left, unrated
- **Ownership:** Inter Media Group; Vasil Mero 67 %, Theodhor Çami 33 % ([MOM](https://albania.mom-gmr.org/en/media/detail/outlet/euronewsal-1/)).
- **Headlines:** 11 of the 15 on the protests relay Rama's statements and framing:
  - "Rama: violence at the protest by ANTIFA radicals and criminals disguised as students"
  - "Rama: the protest was financed by organised crime and foreign money"
  - "These are not students, they have criminal records"

  The opposition gets 3 (Berisha twice, PD's Gjoni once). Protesters appear mainly through Rama's quotes.
- **Context:** ODIHR found most Albanian outlets are perceived as aligned with the ruling party ([SafeJournalists summary](https://safejournalists.net/media-freedom-under-pressure-osce-odihr-2025-parliamentary-elections-final-report-confirms-structural-threats-to-journalists-and-pluralism-in-albania/)).
- **Rating:** two signals (framing, balance) point the same way.

### BalkanWeb (AL): lean right, unrated
- **Ownership:** Focus Media News, part of Irfan Hysenbelliu's Focus Group, which also owns News24 and Gazeta Shqiptare ([MOM](https://albania.mom-gmr.org/en/media/detail/outlet/balkanwebcom/)).
- **Conflict with the government:** the group has been in open conflict with the Rama government since the 2022 demolition of Hysenbelliu's hotel ([BIRN](https://balkaninsight.com/2022/09/02/albania-media-mogul-claim-government-attacked-his-businesses-over-editorial-line/bi/)).
- **Headlines:** most of the 41 on Rama frame him negatively:
  - "Rama lied shamelessly about Erion"
  - "officially a regime is being installed"
  - "Rama, the one who ordered barbaric violence"

  Opposition and protest voices get prominence.
- **Not the Democratic Party's outlet:** it also runs headlines against Berisha ("Berisha acts as the prime minister's crutch, we have a Rama-Berisha regime"). In May 2026 Berisha attacked the group for allegedly courting Rama ([SafeJournalists](https://safejournalists.net/albania-political-rhetoric-against-media-continues-with-latest-attack-on-news24-panorama-and-balkanweb/)).
- **Rating:** two signals (conflict with the PS government, framing). Lean right, not right.

### RTSH (AL): lean left, unrated
- **Ownership:** the public broadcaster. ODIHR (2025) found that appointments to its governing bodies lack safeguards. IPI and partners are pressing for a "democratic reform" of RTSH ([IPI](https://ipi.media/albania-democratic-reform-of-public-broadcaster/), [SafeJournalists](https://safejournalists.net/albania-rtsh-annual-report-2025-highlights-reform-efforts-but-raises-concerns-on-governance-and-transparency/)).
- **Headlines:** nearly all of the 17 naming Rama relay his statements and framing:
  - "Rama: the Democratic Party is 'the mother of violence'"
  - "Rama publishes data on 45 violent protesters: paid by organised crime"
  - "Rama publishes footage from the meeting with the young man"

  The opposition leader gets 3.
- **Note:** Rama has also criticised RTSH publicly, and its reform with the EBU is ongoing. The rating is about its coverage in October 2026.

### Faktoje.al (AL): center, very high
- **Standards:** Albania's only IFCN signatory, since January 2020 ([Faktoje](https://faktoje.al/faktoje-the-first-organization-in-albania-that-joins-the-international-fact-checking-network)), and an EFCSN member ([EFCSN](https://members.efcsn.com/application/applicationfaktoje0510)).
- **Ownership and funding:** an NGO funded by international donors under a published funding policy.
- **Scope:** checks the statements of every party.

### Portalb.mk (MK): center (low), high
- **Origins:** Albanian-language portal launched in Skopje in 2012 as a project of the Metamorphosis Foundation ([Metamorphosis](https://metamorphosis.org.mk/en/proekti_arhiva/independent-news-portal-in-albanian-portalb-mk/)).
- **Transparency:** publishes its editorial guidelines and a [Journalism Trust Initiative transparency report](https://www.jti-app.com/report/AvPy9exXb1edDqkn/9) (2025).
- **Headlines (n=3):** the opposition SDSM's criticism of Prime Minister Mickoski, and BDI's criticism of a VLEN minister. Both sides covered.

## Addendum 2026-11-19: five outlets added on 2026-11-18

A2 CNN, KosovaPress, Klan Kosova, ATA and Monitor were added to the registry on 2026-11-18 (news sitemaps or RSS, [SOURCES.md](SOURCES.md)) with every rating unrated. This review applied the method above to them. **All five stay unrated in perspective and factuality.** Only ownership is filled in, from public records.

### Why perspective cannot be rated yet

The method rates perspective from headlines in GJURMË's public API. On 2026-11-19 the API holds **no headline** from any of the five:

```
GET https://gjurm.vercel.app/api/v1/articles?source=<slug>&days=14&q=<term>&page_size=40
```

Every term of the method (`kurti`, `vetevendosje`, `osmani`, `pdk`, `hamza`, `ldk`, `abdixhiku`, `haradinaj`, `rama`, `socialist`, `berisha`, `demokrat`, `veliaj`, `balluku`) returned `total: 0` for `a2news`, `kosovapress`, `klan-kosova`, `ata` and `monitor`. The same query for `balkanweb` and `rama` returned 145, so the API works. `/api/v1/sources` did not list the five outlets: the change that enables them reached the default branch later that day (FlorentLatifi/Gjurm-#74). With n=0 there is nothing to classify, so two of the three signals (framing, balance) cannot be measured. Ownership alone is at most one signal, and one signal does not move a rating. These outlets are not rated center either: the October center ratings rest on headlines that were read, and here there are none.

Headlines were not taken from the outlets' own feeds or sitemaps instead. That would be a different sample from the one the method names, and it could not be repeated through the public API.

**Next step:** re-run the queries above from **2026-12-03**, after 14 days of collection, and rate the five if two signals agree. The January 2027 review, with 60 days, confirms or corrects that.

### Factuality

None of the five has a record either way that meets the evidence table above: no IFCN or EFCSN membership, and no upheld press-council complaints or documented false claims found. Web searches found nothing about accuracy. The fines found concern campaign rules or have unknown grounds. Not rating is not a judgement.

### A2 CNN (AL): unrated, unrated
- **Ownership:** the Ulaj brothers, through the construction group Gener 2 ([Media Ownership Monitor Albania, owners](https://albania.mom-rsf.org/en/owners/individual-owners/)). Wikipedia gives the company as G2 Media sh.p.k. The Media Ownership Monitor included A2 CNN in its sample as an international franchise ([MOM Albania, methodology](https://albania.mom-rsf.org/en/about/methodology/)). The CNN brand is licensed ([A2 CNN](https://a2news.com/english/shqiperia/aktualitet/a2-partner-ekskluziv-informativ-per-cnn-fokuson-strategjine-i1150433)).
- **Ties:** Gener 2 is a large government contractor, for example the Thumanë–Kashar road concession ([Shqiptarja](https://shqiptarja.com/lajm/vendimi-i-keshillit-te-ministrave-miratohet-koncesioni-per-projektimin-dhe-ndertimin-e-aksit-thumanekashar-kontrata-u-anulua-para-2-vitesh)). That is a business tie to the government of the day, not a party office or a public conflict with one camp, so it is noted and **not counted** as a signal.
- **Headlines:** n=0.
- **Factuality:** a 2022 fine of 50,000 lekë from the Central Election Commission concerned campaign coverage rules, not accuracy ([KQZ](https://arkiva.kqz.gov.al/wp-content/uploads/2023/01/Vendim-nr.-25-date-19.12.2022-pranim-shqyrtim-K.A-nr.-1213-14-dhe-pezullimi-shqyrtimit.pdf)). Not rated.

### KosovaPress (XK): unrated, unrated
- **Ownership:** a private news agency, founded on 4 January 1999 during the war and independent since September 2000 ([Wikipedia](https://en.wikipedia.org/wiki/Kosova_Press)). Its own pages name Skender Krasniqi as founder and president ([ABNA-SE](https://abnase.com/kosova-press/)). The shareholders are not publicly documented.
- **Standards:** a member of the European Alliance of News Agencies since 2022 ([EANA](https://newsalliance.org/news/the-european-alliance-of-news-agencies-welcomes-kosova-press-as-new-member-and-stefano-de-alessandri-ceo-of-ansa-as-new-member-of-the-board)). That is a professional membership, not a published editorial standard, so it does not count as evidence for factuality.
- **Ties:** none to a party documented.
- **Headlines:** n=0.

### Klan Kosova (XK): unrated, unrated
- **Ownership:** its parent is KGO Media Investments ([IFJ](https://www.ifj.org/media-centre/news/detail/category/press-releases/article/kosovo-ifj-efj-and-media-freedom-groups-call-for-klan-kosova-business-certificate-issue-to-be-resolved)). Press reports name Shkëlqim Devolli, of the Devolli Group, as owner ([OBC Transeuropa](https://www.balcanicaucaso.org/en/?p=272220)). Earlier research cites it as an example of concealed ownership ([Peace Institute](https://www.mirovni-institut.si/wp-content/uploads/2012/12/Media-Ownership-and-Finances-in-Kosovo_0.pdf)).
- **Possible signal (one):** a public conflict with the governing camp. In June 2023 the Ministry of Industry, Entrepreneurship and Trade suspended Klan Kosova's business certificate and filed criminal charges against its representatives. The Commercial Court suspended the decision, and IFJ, EFJ, ECPMF and ARTICLE 19 called it a threat to media freedom ([ARTICLE 19](https://www.article19.org/resources/kosovo-lift-suspension-on-klan-kosova-and-protect-media-freedom/), [Prishtina Insight](https://prishtinainsight.com/courts-decision-to-postpones-govt-decision-to-close-tv-channel-applauded-by-international-community/)). Former staff told reporters the owners pushed an agenda for political influence. Those are anonymous accounts, not documented ties.
- **Headlines:** n=0. One signal alone, so no lean. It is to be checked against headlines in January.

### ATA, Albanian Telegraphic Agency (AL): unrated, unrated
- **Ownership:** the official news agency of the Albanian government ([Wikipedia](https://en.wikipedia.org/wiki/Albanian_Telegraphic_Agency)), funded entirely from the state budget. The State Media Monitor profile calls it an official government news service ([State Media Monitor](https://statemediamonitor.com/2025/09/albanian-telegraphic-agency-atsh/)). It is a member of EANA, AMAN and ABNA-SE.
- **Possible signal (one):** state control means closeness to the government. In Albania today that is the left camp (PS), as with RTSH. Without headlines that is one signal, and it does not move the rating.
- **Headlines:** n=0.

### Monitor (AL): unrated, unrated
- **Ownership:** Albania's business and economy weekly, launched in 2000 by Edmond Leka. It is published by Media Union LLC, wholly owned by Union Group (the Leka family), with records in the National Business Registry ([MOM Albania: Monitor](https://albania.mom-rsf.org/en/media/detail/outlet/monitor/), [MOM Albania: Union Grup](https://albania.mom-rsf.org/en/owners/companies/detail/company/company/show/union-grup-llc/)).
- **Ties:** none to a party documented.
- **Headlines:** n=0.

### Limits of this addendum
- Several sources (the Media Ownership Monitor, State Media Monitor, OBC Transeuropa) were reachable only through search-result excerpts, not opened in full, from the review machine. The January review should confirm the ownership entries on the pages themselves.
- The Kosovo Press Council and the IMC decision registers could not be searched directly.

## Review 2026-12-03: the five outlets added on 2026-11-18

The five were collected from 2026-11-19, so this review has the 14 days of headlines the [2026-11-19 addendum](#addendum-2026-11-19-five-outlets-added-on-2026-11-18) waited for. It uses the same method, terms and API as the October review:

```
GET https://gjurm.vercel.app/api/v1/articles?source=<slug>&days=14&q=<term>&page_size=40   (every page)
```

On 2026-12-03 all five are active and verified in `/api/v1/sources`. The sample covers headlines published 19 Nov – 3 Dec 2026.

| Outlet | Unique headlines | By term (matches) |
|---|---|---|
| A2 CNN | 94 | rama 42, berisha 22, veliaj 18, socialist 14, kurti 8, demokrat 4 |
| KosovaPress | 81 | kurti 33, rama 22, pdk 9, haradinaj 9, berisha 4, ldk 3, osmani 2, abdixhiku 2, veliaj 1 |
| Klan Kosova | 147 | kurti 74, rama 37, haradinaj 11, osmani 8, pdk 9, abdixhiku 5, veliaj 4, berisha 3, ldk 1, socialist 1, demokrat 1 |
| ATA | 86 | rama 54, berisha 19, kurti 6, demokrat 3, socialist 2, pdk 1, veliaj 1 |
| Monitor | 3 | rama 2, socialist 1 |

Each headline was read and classed as *relays one side*, *frames one side negatively* or *neutral / both sides*. Off-topic matches were set aside: Prishtina's mayor Përparim Rama (LDK) when a term meant Edi Rama, footballers and singers named Osmani, and Spain's socialists. The counts below are approximate, from one reader.

**Search term note.** `vetevendosje` matches nothing in any outlet, and `vetëvendosje` matches nothing either. Headlines name the governing party's leader instead. `VV` adds 14 headlines at Klan Kosova and 3 at KosovaPress, mostly about stories already in the sample through `kurti`. The method's terms were kept as they are.

The window was dominated by:
- in Albania, PS's preparations for the Tirana by-election of 9 May, the 2027 budget, the 28 November opposition protest and the shooting of PD MP Kliti Hoti, and Rama's visits to North Macedonia and Bulgaria;
- in Kosovo, the Kurti government's report on its record, the upcoming interpellation on the strategic dialogue with the US, PDK's initiative on the Specialist Chambers, and the Mother Teresa mural dispute between Prishtina's mayor and the government.

### A2 CNN (AL): center (low), unrated
- **Headlines (n=94):**
  - Rama and the government: about 37. These are official business and PS statements, relayed. Examples: "Rama paralajmëron socialistët në Asamblenë e Tiranës: Kush nuk kryen detyrat, nuk ka vend në PS!" and "Rama prezanton sistemin unik të gjobave".
  - Berisha and PD: about 25, including their harshest charges, always attributed. Examples: "Deputeti i PD u plagos në protestë, Berisha nga spitali: U qëllua me urdhër politik të Ramës" and "“Parlament me kriminelë e porositës vrasjesh”, Berisha akuza të rënda në Kuvend".
  - Kurti: 8, neutral.
  - Veliaj's trial and health: 12, reported straight.
- **Framing in its own voice:** rare, and both ways. Two touches are ironic about PS: "PS me dorën në zemër, u plotëson demokratëve dy kërkesa" and "Socialistët ecin të vetëm përpara". It also carries criticism of Berisha: "Koçi: Berisha s’do një kandidat në Tiranë që ta rivalizojë".
- **Ownership:** the Gener 2 business tie (2026-11-19 addendum) is not a party tie and is not counted.
- **Rating:** no signal points one way, so center.

### KosovaPress (XK): center (low), unrated
- **Headlines (n=81):**
  - The Kurti government: about 25, statements relayed. Examples: "Kurti para Samitit në Bruksel: Kosova kërkon statusin e vendit kandidat për BE" and "Kurti zbulon afatin kur Kosova pritet të prodhojë municionin e parë".
  - PDK, LDK, AAK and Prishtina's LDK mayor: about 30, criticism of the government attributed. Examples: "Reagim i ashpër ndaj Kurtit, deputeti i LDK-së: Pas 7 vjet në pushtet, po na e shet varfërinë si kënaqësi", "Bajrami i reagon Kurtit për raportin e qeverisjes: Çka ka ndodhë me premtimet e tij?" and "Rama akuzon Qeverinë për bllokimin e muralit të Nënës Terezë".
  - Albanian politics: relayed from both sides, including "Sali Berisha: Kliti Hoti u qëllua me urdhër politik".
- **Framing:** statement-based, none in its own voice. One headline under the economy, "Kosova në rrezik të humbë miliona euro nga BE-ja, Qeveria Kurti nën kritika për reformat e parealizuara", reports criticism without naming who makes it.
- **Topics:** frequent coverage of KLA remembrance and of Haradinaj's messages ("Haradinaj në 14-vjetorin e shpalljes së pafajësisë në Hagë"). That is a choice of topics, not framing of a party.
- **Ownership:** no party tie documented.
- **Rating:** center.

### Klan Kosova (XK): center (low), unrated
- **Headlines (n=147):**
  - Opposition criticism of the Kurti government: about 32. Many come from its own debate programmes (the "(VIDEO)" headlines). Examples: "Sadiku i LDK-së për Qeverinë Kurti: Këta nuk janë veç të dështuar, por edhe mashtrues (VIDEO)", "Kajtazi për Qeverinë Kurti: Ka dështuar në të gjitha fushat (VIDEO)" and "Bajrami rendit premtimet e parealizuara të Kurtit: Ku shkuan 20 miliardë euro?".
  - The government's own statements and activity: about 28. Examples: "Kurti në Bruksel: Kosovës t’i jepet statusi i vendit kandidat, Serbia ta dorëzojë Radoiçiqin" and "Përurohet ura e tretë mbi lumin Ibër në Mitrovicë, Kurti jep detaje për projektin".
- **Framing in its own voice:** rare and both ways. Against the government: "Raporti 57-faqësh: Vetëlavdërohet Kurti edhe për dështime (VIDEO)", and a colloquial "Kurti në Bruksel: Lyp status kandidati". Against the opposition: "Dështon protesta e organizuar kundër Kurtit, mungojnë qytetarët".
- **Ownership signal:** the documented public conflict with the Vetëvendosje government over its business certificate (2023; 2026-11-19 addendum).
- **Rating:**
  - Balance tilts slightly towards opposition voices (32 to 28). The governing party is the one under scrutiny, and the tilt is not clear enough to count as a second signal.
  - One signal does not move the rating, so center.
  - Of the five, this is the outlet closest to a lean. The January review should compare its share of opposition criticism with the other Kosovo outlets over 60 days.

### ATA (AL): center (low), unrated
- **Headlines (n=86):**
  - Rama: about 55. Most are the prime minister's official business, such as the North Macedonia and Bulgaria visits and the EU summit: "Rama nga Sofja: Integrimi duhet të përfshijë të gjithë Ballkanin, Kosovës t’i jepet statusi i vendit kandidat në BE". Five or six are PS party messages from its Tirana assembly: "Rama: Do ta fitojmë sërish Tiranën më 9 maj, PS rruga nga kalon amaneti kombëtar i bashkimit me Europën".
  - Berisha: about 20, relayed with his harshest charges. Examples: "Berisha: Buxheti i miratuar, vjedhja më e madhe në historinë e vendit", "Berisha: Ky është parlamenti më kriminal në historinë e Shqipërisë" and "Berisha uron Ditën e Pavarësisë: Sot protestë kombëtare, të gjithë në shesh".
- **Framing:** none in its own voice.
- **Balance:** both camps appear on the same events: the budget, 28 November and the opposition protest. One gap: the agency carried Berisha's visit to the wounded MP and his thanks to international parties, but not his charge that Rama ordered the shooting, which A2 CNN and KosovaPress carried.
- **Ownership signal:** the government's own news agency, fully state-funded (2026-11-19 addendum).
- **Rating:**
  - Rama's volume reflects official business, which a state agency is there to report. On party politics the opposition gets at least as much space as PS: about 20 Berisha headlines against 5 or 6 PS ones.
  - One signal does not move the rating, so center.
  - To be re-checked in January, with the share of party (not state) news for each camp.

### Monitor (AL): unrated, unrated
- **Headlines (n=3):** "Prezantohet sistemi e-Gjoba, Rama: Nuk do të ketë më gjoba me letër, 54 institucione online". The other two are about Nvidia and Spain's election.
- **Rating:** a business and economy weekly whose headlines rarely name a party. Three headlines are too few to rate, so it stays unrated. Its political coverage may be in articles that GJURMË does not read (ADR-003).

### Factuality
No new record was looked for in this review. All five stay unrated, as on 2026-11-19.

### Limits of this review
- **Short window.** Fourteen days, event-driven, and one reader's classification.
- **Headlines only.** Story selection and opinion pages are not measured.
- **A2 CNN's back issues.** Its back issues reached the database on 2026-11-19, but the sample starts the same day, so they are not in it.

## Limits
- **Five days of headlines.** Event-driven and short. The next review should use at least 60 days and add opinion sections.
- **Headlines, not articles.** GJURMË does not store article text (ADR-003), so story selection and the body of the article are not measured.
- **Four Kosovo outlets have no public ownership record** (Reporteri, Lajmi.net, Sinjali, Ekonomia Online). Their owners could have ties this review cannot see.
- **No numeric "share of left/right".** One person's reading of 536 headlines is a structured judgement, not a measurement. The headline queries above let anyone repeat it.
