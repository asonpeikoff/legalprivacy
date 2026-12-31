"""Interest personas: coherent, harmless themes for the noise (optional).

Idea from NoisyCompany and phantom-noise. Uniform randomness is easy to filter out:
a real person has a handful of steady interests. With personas on, a few themes are
active at a time (3 by default), chosen from the ones you allow, and they change every
so often (10 days by default). A share of visits and searches then follows them.

The draw is seeded from a random value saved in your settings, so it stays stable for
the period on this computer but differs from everyone else's.
"""
from __future__ import annotations

import hashlib
import random
import time
from collections import Counter
from collections.abc import Callable, Iterable

# Mainstream, safe sites and everyday searches per theme.
CATEGORIES: dict[str, dict] = {
    "Data science": {"sites": {"aclanthology.org": 2, "airflow.apache.org": 2, "ai.google": 5, "aijobs.net": 1,
                               "archive.ics.uci.edu": 2, "arxiv.org": 12, "aws.amazon.com/sagemaker/": 5, "chromadb.com": 2,
                               "cloud.google.com/bigquery": 5, "colab.research.google.com": 12, "commoncrawl.org": 1,
                               "cs229.stanford.edu": 2, "d3js.org": 5, "data.gov": 5, "data.worldbank.org": 5, "data.un.org": 2,
                               "datalemur.com": 2, "datasetsearch.research.google.com": 2, "dbt.com": 2, "deepmind.google": 5,
                               "distill.pub": 1, "dvc.org": 2, "duckdb.org": 5, "fast.ai": 2, "feast.dev": 1, "flourish.studio": 2,
                               "flowingdata.com": 2, "greatexpectations.io": 2, "huggingface.co": 12, "huggingface.co/spaces": 5,
                               "icml.cc": 2, "jmlr.org": 2, "jupyter.org": 5, "kafka.apache.org": 5, "labelstud.io": 2,
                               "leetcode.com": 12, "lightgbm.readthedocs.io": 2, "matplotlib.org": 5, "mathworld.wolfram.com": 5,
                               "mlflow.org": 2, "ocw.mit.edu": 5, "onnx.ai": 2, "openreview.net": 5, "optuna.org": 2,
                               "otexts.com/fpp3/": 2, "paperswithcode.com": 1, "plotly.com": 5, "pola.rs": 2, "posit.co": 5,
                               "powerbi.microsoft.com": 5, "pytorch.org": 12, "scikit-learn.org": 5, "scipy.org": 5,
                               "seaborn.pydata.org": 5, "spark.apache.org": 5, "sqlbolt.com": 2, "statquest.org": 2,
                               "stats.stackexchange.com": 5, "streamlit.io": 5, "tensorflow.org": 12, "towardsdatascience.com": 5,
                               "wandb.ai": 5, "www.analyticsvidhya.com": 5, "www.comet.com": 2, "www.coursera.org": 12,
                               "www.datacamp.com": 5, "www.dataquest.io": 2, "www.datasciencecentral.com": 2,
                               "www.deeplearning.ai": 5, "www.edx.org": 12, "www.evidentlyai.com": 2, "www.freecodecamp.org": 12,
                               "www.geeksforgeeks.org": 12, "www.getdbt.com": 2, "www.github.com": 12, "www.google.com": 12,
                               "www.gradio.app": 5, "www.hackerrank.com": 12, "www.itl.nist.gov/div898/handbook/": 2,
                               "www.kaggle.com": 12, "www.kdnuggets.com": 5, "www.langchain.com": 5, "www.llamaindex.ai": 2,
                               "www.machinelearningmastery.com": 5, "www.microsoft.com/microsoft-fabric": 5,
                               "www.nature.com/natmachintell/": 2, "www.numpy.org": 5, "www.openintro.org": 2, "www.openml.org": 2,
                               "www.openai.com": 12, "www.ourworldindata.org": 5, "www.pandas.pydata.org": 5, "www.python.org": 12,
                               "www.r-bloggers.com": 5, "www.r-project.org": 5, "www.ray.io": 2, "www.realpython.com": 5,
                               "www.reddit.com/r/datascience/": 5, "www.reddit.com/r/MachineLearning/": 5, "www.roboflow.com": 5,
                               "www.semanticscholar.org": 5, "www.snowflake.com": 5, "www.stackoverflow.com": 12,
                               "www.statlearning.com": 2, "www.statology.org": 5, "www.stratascratch.com": 2, "www.tableau.com": 5,
                               "www.tensorflow.org": 12, "www.thegradient.pub": 2, "www.trychroma.com": 2, "www.wolfram.com": 5,
                               "www.xgboost.ai": 2, "zenodo.org": 5, "pypi.org": 5, "docs.python.org": 5, "cran.r-project.org": 2,
                               "statsmodels.org": 2},
                     "queries": ["{t}", "{t} example", "how to {t}", "{t} python", "{t} explained", "{t} pandas",
                                 "{t} stack overflow", "{t} vs", "best way to {t}"],
                     "topics": ["pandas groupby", "random forest hyperparameters", "train test split", "cross validation",
                                "logistic regression", "xgboost vs lightgbm", "pca explained", "confusion matrix",
                                "roc auc", "time series forecasting", "fine tune transformers", "sql window functions",
                                "numpy broadcasting", "matplotlib subplots", "bayesian inference", "causal inference",
                                "feature engineering", "k-means clustering", "gradient descent", "jupyter shortcuts",
                                "polars vs pandas", "data leakage", "shap values", "imbalanced classes",
                                "duckdb parquet", "scikit-learn pipeline", "pytorch dataloader", "embedding similarity"]},
    "Objectivism": {"sites": {"aynrand.org": 6, "atlassociety.org": 6, "aynrandcenter.org": 3, "newideal.aynrand.org": 4,
                               "courses.aynrand.org": 2, "learn.aynrand.org": 2, "aru.aynrand.org": 1, "theobjectivestandard.com": 5,
                               "forum.objectivismonline.com": 4, "www.objectivistliving.com": 2, "www.galtsgulchonline.com": 2,
                               "aynrandlexicon.com": 3, "objectivistmedia.com": 2, "intellectualactivist.com": 2,
                               "objectivismindepth.com": 2, "objectivist.blog": 1, "objectivestandard.org": 1, "thinkingdirections.com": 1,
                               "capitalism.org": 1, "www.aynrandsociety.org": 1, "anthemfoundation.org": 1, "anthemliberty.org": 1,
                               "www.atlascircle.com": 1, "objectivism.au": 1, "aynrandcentre.au": 1, "aynrandinstitute.ca": 1,
                               "aynrandlatam.org": 1, "aynrandjapan.org": 1, "www.aynrand.org.il": 1, "www.aynrand.ph": 1, "aynrand.fr": 1,
                               "www.aynrand.de": 1, "www.objektivisme.no": 1, "www.objectivism.co.uk": 1, "objectivism.ru": 1,
                               "objetivismo.com.br": 1, "objetivismo.org": 1, "www.objektivisten.org": 1, "www.rationalendeavour.com": 1,
                               "thecultureofreasoncenter.com": 1, "wethelivingmovie.com": 1, "www.atlasshruggedmovie.com": 1,
                               "peikofflibrary.com": 1, "checkingpremises.org": 1, "ariwatch.com": 1, "freeobjectivistbooks.org": 1,
                               "tafol.org": 1, "objectivismseminar.com": 1, "www.hbletter.com": 1, "www.networkforafreesociety.com": 1,
                               "ruleofreason.blogspot.com": 1, "gusvanhorn.blogspot.com": 1, "mindofaynrand.wordpress.com": 1,
                               "barbarabranden.com": 1, "chrismatthewsciabarra.com": 1, "marsha-familaro-enright.com": 1,
                               "www.novelphilosophy.academy": 1, "www.libertarianism.org": 2, "reason.com": 3, "www.hoover.org": 1,
                               "iea.org.uk": 1, "legalizingprivacy.substack.com": 4, "bitsnbytes.blog": 1, "solohq.org": 1,
                               "rebirthofreason.com": 1, "objectivistanswers.com": 1, "iamobjectivist.com": 1,
                               "www.irreplaceable-spark.com": 1, "scottholleran.substack.com": 1, "rachewsky.substack.com": 1,
                               "stewartmargolis.substack.com": 1, "thelivingego.substack.com": 1, "prophetofcausation.substack.com": 1,
                               "objectobot.substack.com": 1, "aynrandcentre.substack.com": 1, "raymondniles.substack.com": 1,
                               "enb.substack.com": 1, "tomminc.substack.com": 1, "edscriver.substack.com": 1, "alexepstein.substack.com": 1,
                               "equaltoreality.substack.com": 1, "andersingemarson.substack.com": 1, "chrismatthewsciabarra.substack.com": 1,
                               "briancarterobjectivist.substack.com": 1, "theromanticobserver.substack.com": 1,
                               "reasonmagazine.substack.com": 1, "objectivist.substack.com": 1, "objectivistobjections.substack.com": 1,
                               "reasonforliving.substack.com": 1, "theendeavourist.substack.com": 1, "ileneskeen.substack.com": 1,
                               "theatlassocietyltd.substack.com": 1, "anthemism.substack.com": 1, "americanobjectivist.substack.com": 1,
                               "objectivisme.substack.com": 1, "jamiehmiller.substack.com": 1, "jonhersey.substack.com": 1,
                               "statesmenacademy.substack.com": 1, "luctravers.substack.com": 1, "atlasshrugged80.substack.com": 1,
                               "voicesofliberty.substack.com": 1, "novelvirtue.substack.com": 1, "brainsmatter.substack.com": 1,
                               "dontletitgo.substack.com": 1, "appliedlibertarian.substack.com": 1, "kurtkeefner.substack.com": 1},
                   "queries": ["{t}", "{t} explained", "{t} summary", "{t} quotes", "what is {t}", "{t} podcast"],
                   "topics": ["objectivism", "Ayn Rand", "Atlas Shrugged", "The Fountainhead", "Anthem novella", "We the Living",
                              "rational egoism", "the virtue of selfishness", "capitalism the unknown ideal", "individual rights",
                              "objectivist epistemology", "Leonard Peikoff", "Harry Binswanger", "Yaron Brook", "John Galt",
                              "Atlas Society events", "free market economics", "reason and individualism"]},
    "AI tools": {"sites": {"chatgpt.com": 6, "duck.ai": 3, "openai.com": 4, "claude.ai": 5, "www.anthropic.com": 3, "gemini.google.com": 4,
                           "chat.mistral.ai": 3, "mistral.ai": 2, "www.perplexity.ai": 4, "huggingface.co": 5,
                           "copilot.microsoft.com": 2, "grok.com": 2, "www.deepseek.com": 2, "cohere.com": 1,
                           "ai.meta.com": 2, "ollama.com": 2, "lmarena.ai": 2, "www.linkedin.com": 3,
                           "www.linkedin.com/feed/": 2, "www.linkedin.com/jobs/": 2},
                 "queries": ["{t}", "{t} explained", "best {t}", "{t} vs", "how does {t} work"],
                 "topics": ["large language models", "prompt engineering", "open weight models", "AI coding assistants",
                            "retrieval augmented generation", "AI agents", "fine tuning", "model context protocol",
                            "AI safety research", "local LLM", "speech to text", "image generation"]},
    "Shopping": {"sites": {"www.ebay.com": 8, "www.amazon.com": 8, "www.walmart.com": 4, "www.target.com": 4,
                           "www.bestbuy.com": 4, "www.homedepot.com": 3, "www.costco.com": 3, "www.newegg.com": 3,
                           "www.bhphotovideo.com": 2, "www.etsy.com": 4, "www.lowes.com": 2, "www.wayfair.com": 2,
                           "www.ikea.com": 2, "www.rei.com": 2, "www.macys.com": 1, "www.kohls.com": 1,
                           "www.aliexpress.com": 2, "www.slickdeals.net": 2, "camelcamelcamel.com": 1,
                           "www.thriftbooks.com": 1, "www.abebooks.com": 1, "www.zappos.com": 1},
                 "queries": ["{t}", "{t} price", "best {t}", "{t} reviews", "{t} used", "{t} deals", "buy {t}"],
                 "topics": ["usb c hub", "mechanical keyboard", "standing desk", "noise cancelling headphones",
                            "running shoes", "coffee grinder", "backpack", "monitor arm", "used books", "desk lamp",
                            "external ssd", "winter jacket", "vintage camera lens", "kitchen scale", "air purifier"]},
    "My own corners": {"sites": {"huggingface.co/peikoff": 4, "github.com/posocap": 4, "www.ason.pw": 3, "peikoff.net": 3,
                                 "atlas.peikoff.net": 3, "www.postsocialist.com": 2, "www.royalroad.com": 4,
                                 "dungeon-crawler-carl.fandom.com": 3, "www.justwatch.com": 3, "tubitv.com": 3, "pluto.tv": 3,
                                 "www.pbs.org/newshour/": 3, "www.udemy.com/aynrand/": 3, "mistral.ai/products/studio/": 3,
                                 "www.heygen.com": 3, "pavlok.com": 2, "www.uber.com": 1, "ipawrescue.org": 1,
                                 "www.thermofisher.com": 1, "tor.taxi": 1},
                       "queries": ["{t}", "{t} wiki", "{t} where to watch", "{t} review", "{t} explained"],
                       "topics": ["dungeon crawler carl", "litrpg", "dirty bomb", "studio mistral", "election results",
                                  "Atlas Shrugged Part II", "Juan Williams", "Arye Gross", "twister movie streaming",
                                  "ayn rand courses", "ai avatar video", "wearable habit device"]},
    # Bookmarks: public pages of sites from the app's author's own bookmarks (home, product or article pages only: never an
    # account, sign-in, admin or personal page). Weights follow how often such sites are visited; parler.com was bookmarked
    # four times, so it leads. Every domain was checked against a search result for the bookmark's title.
    "Bookmarks": {"sites": {"www.parler.com": 8, "nano-gpt.com": 6, "savethecat.com": 5, "www.buffaloarms.com": 4,
                            "www.synthesia.io": 4, "americanguncraft.com/products/": 3, "www.usps.com": 3,
                            "medvidi.com/services/adhd-treatment/": 2, "www.pasadenapawnandgun.com": 2,
                            "www.booksbutterfly.com/bookpromotion/buybookpromotionslot/": 2,
                            "www.digimetmetronomes.com": 1, "tympanus.net/Development/RepeatingImageTransition/": 1,
                            "xeniaioannou.substack.com/p/labour-does-not-create-profit": 1},
                  "queries": ["{t}", "{t} review", "{t} price", "{t} explained"],
                  "topics": ["save the cat beat sheet", "story structure", "lever action rifle", "ai video avatar",
                             "chat models pay per use", "book promotion", "band metronome", "css image transition"]},
    "Authors and readers": {"sites": {"www.bookbub.com": 5, "reedsy.com": 5, "www.royalroad.com": 4, "www.goodreads.com": 4,
                                      "www.thestorygraph.com": 2, "www.wattpad.com": 2, "www.draft2digital.com": 3,
                                      "www.bookfunnel.com": 3, "storyoriginapp.com": 2, "booksprout.com": 2,
                                      "www.smashwords.com": 1, "www.kobo.com": 2, "www.ingramspark.com": 2,
                                      "writtenwordmedia.com": 2, "www.scribophile.com": 1, "www.authorsguild.org": 2,
                                      "www.publishersweekly.com": 2, "www.librarything.com": 1, "www.audible.com": 3,
                                      "www.scribd.com": 1, "kdp.amazon.com": 1, "www.nanowrimo.org": 1},
                            "queries": ["{t}", "best {t} books", "{t} author tips", "how to market {t}", "{t} new releases"],
                            "topics": ["litrpg", "progression fantasy", "self publishing", "book cover design",
                                       "author newsletter", "audiobook narration", "kindle unlimited", "web serial",
                                       "writing a series", "book marketing", "science fiction", "fantasy"]},
    "Web 2.0": {"sites": {"www.reddit.com": 10, "www.youtube.com": 10, "medium.com": 4, "substack.com": 3, "www.quora.com": 3,
                               "www.pinterest.com": 3, "www.tumblr.com": 2, "imgur.com": 3, "www.twitch.tv": 3, "open.spotify.com": 4,
                               "stackoverflow.com": 5, "github.com": 5, "news.ycombinator.com": 1, "www.zotero.org/peikoff/library": 5, "www.zotero.org": 1,
                               "www.linkedin.com": 3,
                               "www.flickr.com": 1, "www.goodreads.com": 3, "www.yelp.com": 3, "www.etsy.com": 3, "www.ebay.com": 4,
                               "www.craigslist.org": 2, "www.wikihow.com": 3, "www.instructables.com": 2, "archive.org": 4,
                               "www.duolingo.com": 2, "www.netflix.com": 2, "www.hulu.com": 1, "www.zillow.com": 2, "www.airbnb.com": 2,
                               "www.indeed.com": 2, "www.glassdoor.com": 1, "www.nextdoor.com": 1, "www.patreon.com": 2,
                               "www.kickstarter.com": 1, "www.shopify.com": 1, "www.dropbox.com": 1, "www.notion.so": 2, "www.figma.com": 1,
                               "www.canva.com": 2, "www.trello.com": 1, "slack.com": 1, "discord.com": 2, "www.paypal.com": 2,
                               "www.last.fm": 1, "soundcloud.com": 2, "bandcamp.com": 2, "letterboxd.com": 2, "www.strava.com": 1,
                               "www.meetup.com": 2},
                "queries": ["{t}", "{t} reddit", "{t} youtube", "best {t}", "{t} reviews", "how to {t}"],
                "topics": ["lofi playlist", "sourdough starter", "standing desk", "mechanical keyboard", "cheap flights", "used bike",
                           "home workout", "language learning", "board game night", "vintage camera", "retro games", "houseplants",
                           "podcast recommendations", "free fonts", "sci-fi short stories", "budget travel", "3d printing", "chess openings"]},
    "Wikipedia": {"sites": {"en.wikipedia.org/wiki/Python_(programming_language)": 1, "en.wikipedia.org/wiki/Juan_Williams": 1,
                                 "en.wikipedia.org/wiki/Arye_Gross": 1, "en.wikipedia.org/wiki/Atlas_Shrugged:_Part_II": 1, "en.wikipedia.org/wiki/Tor_(network)": 1,
                               "en.wikipedia.org/wiki/Linear_regression": 1, "en.wikipedia.org/wiki/Bayes%27_theorem": 1,
                               "en.wikipedia.org/wiki/Random_forest": 1, "en.wikipedia.org/wiki/Ayn_Rand": 1,
                               "en.wikipedia.org/wiki/Objectivism": 1, "en.wikipedia.org/wiki/Atlas_Shrugged": 1,
                               "en.wikipedia.org/wiki/The_Fountainhead": 1, "en.wikipedia.org/wiki/Aristotle": 1,
                               "en.wikipedia.org/wiki/Capitalism": 1, "en.wikipedia.org/wiki/John_Locke": 1,
                               "en.wikipedia.org/wiki/Free_market": 1, "en.wikipedia.org/wiki/Cryptography": 1,
                               "en.wikipedia.org/wiki/Public-key_cryptography": 1, "en.wikipedia.org/wiki/Encryption": 1,
                               "en.wikipedia.org/wiki/Privacy": 1, "en.wikipedia.org/wiki/Information_privacy": 1,
                               "en.wikipedia.org/wiki/Internet_privacy": 1, "en.wikipedia.org/wiki/Machine_learning": 1,
                               "en.wikipedia.org/wiki/Neural_network": 1, "en.wikipedia.org/wiki/Gradient_descent": 1,
                               "en.wikipedia.org/wiki/Statistics": 1, "en.wikipedia.org/wiki/Normal_distribution": 1,
                               "en.wikipedia.org/wiki/Central_limit_theorem": 1, "en.wikipedia.org/wiki/Linux": 1,
                               "en.wikipedia.org/wiki/Debian": 1, "en.wikipedia.org/wiki/Open-source_software": 1,
                               "en.wikipedia.org/wiki/Git": 1, "en.wikipedia.org/wiki/SQL": 1, "en.wikipedia.org/wiki/World_Wide_Web": 1,
                               "en.wikipedia.org/wiki/Hypertext_Transfer_Protocol": 1, "en.wikipedia.org/wiki/Domain_Name_System": 1,
                               "en.wikipedia.org/wiki/Tails_(operating_system)": 1, "en.wikipedia.org/wiki/The_Tor_Project": 1,
                               "en.wikipedia.org/wiki/Mathematics": 1, "en.wikipedia.org/wiki/Calculus": 1,
                               "en.wikipedia.org/wiki/Physics": 1, "en.wikipedia.org/wiki/Chemistry": 1, "en.wikipedia.org/wiki/Biology": 1,
                               "en.wikipedia.org/wiki/Astronomy": 1, "en.wikipedia.org/wiki/Moon": 1,
                               "en.wikipedia.org/wiki/Solar_System": 1, "en.wikipedia.org/wiki/Roman_Empire": 1,
                               "en.wikipedia.org/wiki/Ancient_Greece": 1, "en.wikipedia.org/wiki/Renaissance": 1,
                               "en.wikipedia.org/wiki/Industrial_Revolution": 1, "en.wikipedia.org/wiki/American_Revolution": 1,
                               "en.wikipedia.org/wiki/World_War_II": 1, "en.wikipedia.org/wiki/Cold_War": 1,
                               "en.wikipedia.org/wiki/Chess": 1, "en.wikipedia.org/wiki/Jazz": 1, "en.wikipedia.org/wiki/Classical_music": 1,
                               "en.wikipedia.org/wiki/Impressionism": 1, "en.wikipedia.org/wiki/Architecture": 1,
                               "en.wikipedia.org/wiki/Coffee": 1, "en.wikipedia.org/wiki/Tea": 1, "en.wikipedia.org/wiki/Bread": 1,
                               "en.wikipedia.org/wiki/Pizza": 1, "en.wikipedia.org/wiki/Olive_oil": 1, "en.wikipedia.org/wiki/Cat": 1,
                               "en.wikipedia.org/wiki/Dog": 1, "en.wikipedia.org/wiki/Honey_bee": 1, "en.wikipedia.org/wiki/Oak": 1,
                               "en.wikipedia.org/wiki/Mount_Everest": 1, "en.wikipedia.org/wiki/Pacific_Ocean": 1,
                               "en.wikipedia.org/wiki/Amazon_River": 1, "en.wikipedia.org/wiki/Sahara": 1,
                               "en.wikipedia.org/wiki/Iceland": 1, "en.wikipedia.org/wiki/Japan": 1, "en.wikipedia.org/wiki/Brazil": 1,
                               "en.wikipedia.org/wiki/Canada": 1, "en.wikipedia.org/wiki/New_York_City": 1, "en.wikipedia.org/wiki/Paris": 1,
                               "en.wikipedia.org/wiki/London": 1, "en.wikipedia.org/wiki/Tokyo": 1, "en.wikipedia.org/wiki/Cycling": 1,
                               "en.wikipedia.org/wiki/Marathon": 1, "en.wikipedia.org/wiki/Football": 1,
                               "en.wikipedia.org/wiki/Olympic_Games": 1, "en.wikipedia.org/wiki/Photography": 1,
                               "en.wikipedia.org/wiki/Typography": 1, "en.wikipedia.org/wiki/Film": 1, "en.wikipedia.org/wiki/Television": 1,
                               "en.wikipedia.org/wiki/Novel": 1, "en.wikipedia.org/wiki/Poetry": 1, "en.wikipedia.org/wiki/Philosophy": 1,
                               "en.wikipedia.org/wiki/Epistemology": 1, "en.wikipedia.org/wiki/Ethics": 1, "en.wikipedia.org/wiki/Logic": 1,
                               "en.wikipedia.org/wiki/Economics": 1, "en.wikipedia.org/wiki/Supply_and_demand": 1,
                               "en.wikipedia.org/wiki/Inflation": 1, "en.wikipedia.org/wiki/Stock_market": 1,
                               "en.wikipedia.org/wiki/Bitcoin": 1, "en.wikipedia.org/wiki/Blockchain": 1,
                               "en.wikipedia.org/wiki/Electric_vehicle": 1, "en.wikipedia.org/wiki/Solar_power": 1,
                               "en.wikipedia.org/wiki/Nuclear_power": 1},
                  "queries": ["{t} wikipedia", "{t}", "what is {t}", "history of {t}"],
                  "topics": ["roman empire", "photosynthesis", "stoicism", "bitcoin", "bayes theorem", "jazz history", "ancient greece",
                             "solar system", "the renaissance", "public key cryptography", "industrial revolution", "linux kernel"]},
    "News": {"sites": ["reuters.com", "apnews.com", "bbc.com", "npr.org", "theguardian.com", "aljazeera.com",
                       "dw.com", "pbs.org"],
             "queries": ["latest {t} news", "{t} update today", "what happened with {t}", "{t} explained"],
             "topics": ["election results", "climate summit", "interest rates", "trade talks", "space launch",
                        "supreme court ruling", "wildfire", "transit strike"]},
    "Technology": {"sites": ["arstechnica.com", "theverge.com", "wired.com", "engadget.com", "cnet.com",
                             "tomshardware.com", "stackoverflow.com"],
                   "queries": ["best {t} 2026", "{t} review", "how to set up {t}", "{t} vs alternatives"],
                   "topics": ["mechanical keyboard", "mesh wifi", "laptop for students", "noise cancelling headphones",
                              "home server", "password manager", "external ssd", "4k monitor"]},
    "Cooking": {"sites": ["allrecipes.com", "seriouseats.com", "bonappetit.com", "simplyrecipes.com",
                          "kingarthurbaking.com", "foodnetwork.com", "epicurious.com", "budgetbytes.com"],
                "queries": ["easy {t} recipe", "how to make {t}", "{t} without oven", "best {t} tips"],
                "topics": ["sourdough bread", "chicken curry", "banana bread", "vegetable soup", "pancakes",
                           "lasagna", "stir fry", "chocolate chip cookies"]},
    "Gardening": {"sites": ["gardeningknowhow.com", "rhs.org.uk", "almanac.com", "thespruce.com", "bhg.com",
                            "extension.umn.edu", "gardenersworld.com", "johnnyseeds.com"],
                  "queries": ["when to plant {t}", "how to grow {t}", "{t} care tips", "{t} pests"],
                  "topics": ["tomatoes", "garlic", "roses", "herbs indoors", "potatoes", "raised beds",
                             "hydrangeas", "strawberries"]},
    "Fitness": {"sites": ["runnersworld.com", "healthline.com", "verywellfit.com", "strava.com", "mayoclinic.org",
                          "menshealth.com", "womenshealthmag.com", "nerdfitness.com"],
                "queries": ["{t} for beginners", "{t} routine", "how often should i do {t}", "{t} benefits"],
                "topics": ["running", "stretching", "yoga", "cycling", "strength training", "swimming",
                           "walking", "pilates"]},
    # Everyday life: what almost everyone also does. Mixed into the Data scientist persona so it isn't all data science.
    "Everyday": {"sites": {"mail.google.com": 12, "outlook.live.com": 8, "outlook.office.com": 3, "www.youtube.com": 8,
                           "maps.google.com": 5, "en.wikipedia.org": 5, "www.amazon.com": 5, "calendar.google.com": 3,
                           "drive.google.com": 3, "news.google.com": 3, "www.weather.com": 3, "www.reddit.com": 3,
                           "www.imdb.com": 2, "www.bbc.com": 2, "www.walmart.com": 2, "www.target.com": 1},
                 "queries": ["{t} near me", "best {t}", "{t} reviews", "{t} price", "how to choose {t}",
                             "what time does {t} open", "weather this weekend", "is {t} worth it"],
                 "topics": ["pizza", "coffee shop", "running shoes", "headphones", "laptop deals", "movie times",
                            "birthday gift ideas", "hair salon", "grocery delivery", "bike shop", "train schedule",
                            "air fryer", "backpack", "thai food", "phone case", "board games"]},
    "Travel": {"sites": ["tripadvisor.com", "lonelyplanet.com", "booking.com", "kayak.com", "skyscanner.com",
                         "rick-steves.com", "cntraveler.com", "nomadicmatt.com"],
               "queries": ["things to do in {t}", "best time to visit {t}", "{t} itinerary", "cheap flights to {t}"],
               "topics": ["lisbon", "kyoto", "vancouver", "edinburgh", "mexico city", "copenhagen",
                          "new orleans", "seoul"]},
    "Personal finance": {"sites": ["nerdwallet.com", "investopedia.com", "bankrate.com", "fool.com",
                                   "morningstar.com", "consumerfinance.gov", "marketwatch.com", "kiplinger.com"],
                         "queries": ["{t} explained", "how does {t} work", "best {t} 2026", "{t} calculator"],
                         "topics": ["index funds", "high yield savings", "credit score", "mortgage rates",
                                    "budgeting app", "roth ira", "emergency fund", "car insurance"]},
    "Science": {"sites": ["nature.com", "sciencedaily.com", "space.com", "scientificamerican.com", "phys.org",
                          "newscientist.com", "nasa.gov", "quantamagazine.org"],
                "queries": ["how does {t} work", "latest discoveries in {t}", "{t} explained simply", "what is {t}"],
                "topics": ["black holes", "crispr", "fusion energy", "exoplanets", "quantum computing",
                           "ocean currents", "volcanoes", "dinosaurs"]},
    "Movies & TV": {"sites": ["imdb.com", "rottentomatoes.com", "metacritic.com", "vulture.com", "variety.com",
                              "avclub.com", "letterboxd.com", "tvguide.com"],
                    "queries": ["{t} review", "{t} ending explained", "best {t} of the year", "{t} release date"],
                    "topics": ["sci-fi movies", "documentaries", "crime series", "animated films", "sitcoms",
                               "thrillers", "fantasy shows", "period dramas"]},
    "Sports": {"sites": ["espn.com", "cbssports.com", "bbc.com", "theathletic.com", "nba.com", "nfl.com",
                         "mlb.com", "skysports.com"],
               "queries": ["{t} scores", "{t} schedule", "{t} standings", "{t} highlights"],
               "topics": ["premier league", "nba", "nfl", "tennis", "formula 1", "mlb", "cycling tour", "rugby"]},
    "Home & DIY": {"sites": ["familyhandyman.com", "thisoldhouse.com", "homedepot.com", "lowes.com",
                             "apartmenttherapy.com", "hgtv.com", "ikea.com", "bobvila.com"],
                   "queries": ["how to fix {t}", "diy {t}", "{t} cost", "best {t} for small spaces"],
                   "topics": ["leaky faucet", "drywall hole", "shelves", "squeaky door", "paint a room",
                              "storage ideas", "window insulation", "deck stain"]},
    "Books": {"sites": ["goodreads.com", "bookshop.org", "theguardian.com", "lithub.com", "kirkusreviews.com",
                        "openlibrary.org", "penguinrandomhouse.com", "audible.com"],
              "queries": ["best {t} books", "{t} book recommendations", "books like {t}", "{t} reading list"],
              "topics": ["mystery", "historical fiction", "science fiction", "biography", "fantasy",
                         "self help", "poetry", "classic novels"]},
    # Simulated crypto interest: public price pages, block explorers, exchanges' public price pages and crypto news.
    # Reading only: no wallets, sign-ins, orders or keyed APIs (engines._MONEY_STEPS keeps link-following off those).
    "Cryptocurrency": {"sites": {"coinmarketcap.com": 10, "www.coingecko.com": 10, "www.coindesk.com": 6,
                                 "cointelegraph.com": 6, "decrypt.co": 4, "www.theblock.co": 3, "bitcoinmagazine.com": 3,
                                 "mempool.space": 6, "www.blockchain.com/explorer": 4, "etherscan.io": 6,
                                 "blockchair.com": 3, "solscan.io": 2, "ultrasound.money": 1, "defillama.com": 4,
                                 "l2beat.com": 2, "messari.io": 2, "bitcoin.org": 3, "ethereum.org": 4,
                                 "www.coinbase.com/price": 5, "www.kraken.com/prices": 4, "www.gemini.com/prices": 2,
                                 "www.tradingview.com/markets/cryptocurrencies/": 3, "www.investopedia.com/cryptocurrency-4427699": 2,
                                 "www.reddit.com/r/Bitcoin/": 4, "www.reddit.com/r/CryptoCurrency/": 4,
                                 "www.reddit.com/r/ethereum/": 2, "github.com/bitcoin/bitcoin": 1, "lightning.network": 1},
                       "queries": ["{t} price", "{t} price today", "{t} news", "{t} chart", "how does {t} work",
                                   "{t} explained", "is {t} a good investment", "{t} vs ethereum", "what is {t}"],
                       "topics": ["bitcoin", "ethereum", "solana", "bitcoin halving", "ethereum gas fees", "stablecoins",
                                  "usdc", "cardano", "bitcoin etf", "lightning network", "hardware wallet", "layer 2",
                                  "defi", "crypto taxes", "block explorer", "bitcoin mempool", "staking rewards",
                                  "dogecoin", "xrp", "chainlink", "proof of stake", "bitcoin fees"]},
    "Banking & payments": {"sites": {"www.chase.com": 6, "www.bankofamerica.com": 5, "www.wellsfargo.com": 4,
                                     "www.capitalone.com": 4, "www.ally.com": 3, "www.discover.com": 3, "www.citi.com": 3,
                                     "www.usbank.com": 2, "www.americanexpress.com": 3, "www.paypal.com": 5,
                                     "venmo.com": 3, "www.zellepay.com": 2, "www.schwab.com": 2, "www.fidelity.com": 3,
                                     "investor.vanguard.com": 2, "www.creditkarma.com": 3, "www.sofi.com": 2,
                                     "www.navyfederal.org": 2, "wise.com": 2, "www.experian.com": 2},
                           "queries": ["{t} hours", "{t} near me", "{t} fees", "{t} app review", "{t} customer service",
                                       "how long does {t} take", "{t} interest rate", "best {t} 2026"],
                           "topics": ["checking account", "savings account", "direct deposit", "wire transfer",
                                      "bank branch", "credit card rewards", "cash back card", "atm fees",
                                      "mobile check deposit", "overdraft protection", "money order", "cd rates"]},
    "Health info": {"sites": {"www.mayoclinic.org": 8, "my.clevelandclinic.org": 6, "www.webmd.com": 6,
                              "www.healthline.com": 5, "www.nhs.uk": 4, "www.drugs.com": 3, "www.verywellhealth.com": 3,
                              "www.hopkinsmedicine.org": 2, "www.medicalnewstoday.com": 3, "kidshealth.org": 2,
                              "www.goodrx.com": 2, "www.zocdoc.com": 2},
                    "queries": ["{t} symptoms", "{t} treatment", "{t} causes", "how long does {t} last",
                                "is {t} contagious", "{t} home remedies", "when to see a doctor for {t}"],
                    "topics": ["common cold", "seasonal allergies", "migraine", "back pain", "vitamin d",
                               "flu shot", "high blood pressure", "sleep apnea", "heartburn", "sprained ankle",
                               "pink eye", "sinus infection", "tennis elbow", "dry skin"]},
    "Jobs & careers": {"sites": {"www.indeed.com": 10, "www.linkedin.com/jobs/": 6, "www.glassdoor.com": 6,
                                 "www.ziprecruiter.com": 4, "www.monster.com": 2, "www.levels.fyi": 3, "wellfound.com": 2,
                                 "www.simplyhired.com": 2, "www.themuse.com": 2, "www.careerbuilder.com": 2,
                                 "www.dice.com": 2, "www.payscale.com": 2, "resumegenius.com": 1},
                       "queries": ["{t} jobs near me", "{t} salary", "{t} interview questions", "how to become a {t}",
                                   "{t} resume example", "remote {t} jobs", "{t} job description"],
                       "topics": ["data analyst", "nurse", "software engineer", "project manager", "electrician",
                                  "teacher", "accountant", "ux designer", "product manager", "pharmacist",
                                  "paralegal", "instructional designer"]},
    "Streaming & video": {"sites": {"www.youtube.com": 12, "www.netflix.com": 6, "www.twitch.tv": 5, "vimeo.com": 3,
                                    "www.hulu.com": 3, "www.max.com": 2, "www.primevideo.com": 3, "www.disneyplus.com": 2,
                                    "tubitv.com": 3, "pluto.tv": 2, "www.crunchyroll.com": 2, "open.spotify.com": 5,
                                    "soundcloud.com": 3, "www.justwatch.com": 3, "nebula.tv": 1, "www.dailymotion.com": 2},
                          "queries": ["{t} streaming", "where to watch {t}", "{t} free", "{t} playlist",
                                      "best {t} right now", "{t} new episodes"],
                          "topics": ["nature documentaries", "lofi music", "cooking shows", "stand up comedy",
                                     "anime", "true crime podcasts", "jazz playlist", "travel vlogs", "classic movies",
                                     "live concerts", "science explainers", "sitcoms"]},
    "Developer docs": {"sites": {"developer.mozilla.org": 10, "docs.python.org": 8, "stackoverflow.com": 10,
                                 "docs.github.com": 5, "learn.microsoft.com": 5, "go.dev/doc/": 3, "doc.rust-lang.org": 3,
                                 "nodejs.org/docs/": 3, "react.dev": 4, "kubernetes.io/docs/": 3, "docs.docker.com": 4,
                                 "man7.org/linux/man-pages/": 2, "git-scm.com/doc": 3, "www.postgresql.org/docs/": 3,
                                 "www.sqlite.org/docs.html": 2, "tailwindcss.com/docs": 2, "devdocs.io": 2,
                                 "www.typescriptlang.org/docs/": 3, "docs.djangoproject.com": 2, "fastapi.tiangolo.com": 2},
                       "queries": ["{t} docs", "{t} example", "{t} error", "{t} syntax", "how to use {t}", "{t} vs"],
                       "topics": ["python asyncio", "rust lifetimes", "css grid", "git rebase", "docker compose",
                                  "postgres index", "typescript generics", "kubernetes ingress", "bash for loop",
                                  "javascript fetch", "go modules", "regex lookahead", "systemd unit file",
                                  "react useeffect"]},
    "Maps & local": {"sites": {"www.google.com/maps": 10, "www.openstreetmap.org": 3, "www.yelp.com": 6,
                               "www.mapquest.com": 2, "www.waze.com/live-map": 2, "www.bing.com/maps": 2,
                               "www.yellowpages.com": 2, "nextdoor.com": 2, "www.gasbuddy.com": 3, "www.weather.com": 5,
                               "www.accuweather.com": 4, "www.opentable.com": 2, "www.groupon.com": 1},
                     "queries": ["{t} near me", "{t} open now", "{t} hours", "directions to {t}", "best {t} near me",
                                 "cheapest {t} near me"],
                     "topics": ["gas station", "pharmacy", "hardware store", "coffee", "urgent care", "post office",
                                "farmers market", "library", "car wash", "laundromat", "ramen", "grocery store",
                                "tire shop", "dog park"]},
    "Gaming": {"sites": {"store.steampowered.com": 8, "www.ign.com": 5, "www.gamespot.com": 4, "www.pcgamer.com": 4,
                         "www.polygon.com": 3, "kotaku.com": 3, "www.rockpapershotgun.com": 2, "steamdb.info": 3,
                         "howlongtobeat.com": 3, "www.nexusmods.com": 2, "www.reddit.com/r/gaming/": 4,
                         "www.reddit.com/r/pcgaming/": 2, "www.gog.com": 2, "www.nintendo.com": 2, "www.xbox.com": 2,
                         "www.playstation.com": 2, "itch.io": 2, "www.speedrun.com": 1},
               "queries": ["{t} guide", "{t} tips", "{t} review", "{t} walkthrough", "best {t} 2026", "{t} patch notes"],
               "topics": ["stardew valley", "minecraft seeds", "elden ring bosses", "baldurs gate 3", "zelda",
                          "factorio", "indie roguelikes", "cozy games", "co-op games", "steam deck",
                          "hades 2", "civilization", "racing games", "puzzle games"]},
}


_REAL: dict[str, list[str]] = {}


def real_queries(theme: str) -> list[str]:
    """Real people's searches on a theme, picked out of MS MARCO (Bing) and GooAQ (Google)
    by tools/build_theme_queries.py and shipped in data/themes/."""
    if theme not in _REAL:
        import gzip
        from .paths import resource_root
        slug = theme.lower().replace(" & ", "_").replace(" ", "_")
        try:
            with gzip.open(resource_root() / "data" / "themes" / f"{slug}.txt.gz", "rt", encoding="utf-8") as fh:
                _REAL[theme] = [ln.strip() for ln in fh if ln.strip()]
        except OSError:
            _REAL[theme] = []
    return _REAL[theme]


def _pick_site(rng: random.Random, sites) -> str:
    """Sites are a list (all equal) or {site: how popular}; popular ones come up more often."""
    if isinstance(sites, dict):
        # Popular sites come up more often, but gently (square root), so a big list is not dominated by a few.
        return rng.choices(list(sites), weights=[w ** 0.5 for w in sites.values()])[0]
    return rng.choice(sites)


def _pick_query(rng: random.Random, theme: str, real_share: float = 0.8) -> str:
    """Mostly a real person's search on the theme; otherwise one made from the theme's topics."""
    real = real_queries(theme)
    if real and rng.random() < real_share:
        return rng.choice(real)
    cat = CATEGORIES[theme]
    return rng.choice(cat["queries"]).format(t=rng.choice(cat["topics"]))


def query_for_site(rng: random.Random, site: str, *, interests: Interests | Persona | None = None) -> str | None:
    """A topical search a person might make that leads to this site (never just the site's name), or None."""
    import urllib.parse as _u
    s = site.lower().removeprefix("www.").rstrip("/")
    if s.startswith("en.wikipedia.org/wiki/"):
        title = _u.unquote(site.split("/wiki/", 1)[1].rstrip("/")).replace("_", " ")
        if ":" in title:                                  # Special:Random and the like are not something to search for
            return None
        return rng.choice([f"{title} wikipedia", title, f"what is {title}", f"{title} history"])
    # A site can belong to several themes. Never use phrases from one outside the current rotation.
    if isinstance(interests, Interests) and interests.custom:
        matches = []
        for name in interests.active():
            custom = interests.custom.get(name)
            if custom and any(host.removeprefix("www.") == s for host in custom["sites"]):
                matches.append(custom)
        if matches:
            theme = rng.choice(matches)
            return rng.choice(theme["queries"])  # Validated literal phrases, not built-in templates.
    for theme, cat in CATEGORIES.items():
        if any(k.lower().removeprefix("www.").rstrip("/") == s for k in cat["sites"]):
            return _pick_query(rng, theme)
    return None


def distinct_themes(names: Iterable[str], warn: Callable[[str], None] | None = None) -> list[str]:
    """Count each selected theme once, in the order it first appeared."""
    counts = Counter(names)
    if warn is not None:
        for name, count in counts.items():
            if count > 1:
                warn(f"Duplicate theme '{name}' in extras.interest_list. Only the first entry counts.")
    return list(counts)


class _ThemeSource:
    """Keep the label and the draw together: one site can belong to several themes."""

    def site(self) -> str:
        return self.site_with_theme()[0]

    def query(self) -> str:
        return self.query_with_theme()[0]

    def site_with_theme(self) -> tuple[str, str]:
        theme = self._theme()
        return _pick_site(self.rng, self.categories[theme]["sites"]), theme

    def query_with_theme(self) -> tuple[str, str]:
        theme = self._theme()
        if theme in self.custom:  # Literal phrases, never templates or names of bundled query files.
            return self.rng.choice(self.custom[theme]["queries"]), theme
        return _pick_query(self.rng, theme), theme


class Interests(_ThemeSource):
    """The active themes right now, and sites and searches drawn from them."""

    def __init__(self, rng: random.Random, allowed: list[str] | None = None, active: int = 3,
                 rotate_days: float = 10, salt: str = "", clock=time.time, *, custom: dict | None = None):
        self.rng, self.clock, self.salt = rng, clock, salt or "default"
        self.custom = custom or {}
        self.categories = CATEGORIES | self.custom
        self.allowed = distinct_themes(c for c in (allowed or []) if c in self.categories) or list(self.categories)
        self.active_n = max(1, min(int(active), len(self.allowed)))
        self.rotate_days = max(1.0, float(rotate_days))

    def selection(self) -> tuple[list[str], float | None]:
        """Read the clock once so the active list and next selection agree at a boundary."""
        interval = self.rotate_days * 86400
        period = int(self.clock() // interval)
        seed = hashlib.sha256(f"{self.salt}:{period}".encode()).hexdigest()
        active = random.Random(seed).sample(sorted(self.allowed), self.active_n)
        next_pick = (period + 1) * interval if self.active_n < len(self.allowed) else None
        return active, next_pick

    def active(self) -> list[str]:
        return self.selection()[0]

    def _theme(self) -> str:
        return self.rng.choice(self.active())


DEFAULT_PERSONA = "Default"                        # an ordinary person
RENAISSANCE_MAN = "Renaissance Man"                # the default until Dec 2026 ("Ason", then "Default mix")
# The persona the app starts with. TEMPORARY: Renaissance Man for now, at the owner's request; to make it the ordinary person,
# set this to DEFAULT_PERSONA (nothing else needs to change). The browser extension already starts with DEFAULT_PERSONA.
APP_DEFAULT_PERSONA = RENAISSANCE_MAN
# Older settings files. Nobody chose these: they were simply the default, so they become the present one.
LEGACY_PERSONA_NAMES = {"Ason": APP_DEFAULT_PERSONA, "Default mix": APP_DEFAULT_PERSONA}

# A persona is who the noise mostly looks like: a fixed mix of themes. It's followed
# "mostly" (Settings sets how much); the rest of the noise stays varied.
PERSONAS: dict[str, dict[str, float]] = {
    # The ordinary person: what most people do online. Everyone who never opens Settings shares it, so it must not hold
    # anything unusual: that would mark them as users of this app. Keep out the themes made from its author's own interests
    # (Objectivism, My own corners, Bookmarks, Web 2.0, Wikipedia, Authors and readers).
    DEFAULT_PERSONA: {
        "Everyday": 0.16, "Shopping": 0.11, "News": 0.10, "Streaming & video": 0.10, "Cooking": 0.08, "Movies & TV": 0.08,
        "Maps & local": 0.08, "Sports": 0.07, "Health info": 0.05, "Travel": 0.05, "Home & DIY": 0.05,
        "Banking & payments": 0.04, "Personal finance": 0.03},
    "Data scientist": {"Data science": 0.85, "Everyday": 0.15},     # mostly data science, plus everyday life
    # Data science, Objectivism and a regular person's everyday web, plus randomness (the share the persona does not follow,
    # "How closely it's followed"). Made for the app's author.
    RENAISSANCE_MAN: {
        # data science: 30%
        "Data science": 0.16, "AI tools": 0.08, "Technology": 0.06,
        # Objectivism: 22%
        "Objectivism": 0.22,
        # a regular person: 48% (news light: mostly seen in passing; a little crypto, streaming and local)
        "Everyday": 0.07, "Web 2.0": 0.05, "Wikipedia": 0.06, "Shopping": 0.04, "My own corners": 0.04,
        "Bookmarks": 0.05,
        "Authors and readers": 0.03, "Books": 0.02, "News": 0.02, "Science": 0.01,
        "Cryptocurrency": 0.05, "Streaming & video": 0.02, "Maps & local": 0.02},
    "Developer": {"Technology": 0.6, "Data science": 0.2, "Science": 0.1, "Books": 0.1},
    "Sports fan": {"Sports": 0.7, "Fitness": 0.15, "Movies & TV": 0.15},
    "Student": {"Science": 0.3, "Books": 0.25, "Technology": 0.2, "Movies & TV": 0.15, "Personal finance": 0.1},
    "Home cook and gardener": {"Cooking": 0.5, "Gardening": 0.35, "Home & DIY": 0.15},
    "Traveller": {"Travel": 0.6, "News": 0.15, "Cooking": 0.15, "Personal finance": 0.1},
    "Crypto enthusiast": {"Cryptocurrency": 0.55, "Personal finance": 0.1, "Banking & payments": 0.05,
                          "Technology": 0.1, "News": 0.1, "Web 2.0": 0.1},
    "Job seeker": {"Jobs & careers": 0.5, "Maps & local": 0.15, "Banking & payments": 0.1, "Everyday": 0.15,
                   "News": 0.1},
    "Gamer": {"Gaming": 0.5, "Streaming & video": 0.3, "Technology": 0.1, "Web 2.0": 0.1},
    "Everyday adult": {"Everyday": 0.2, "Maps & local": 0.15, "Banking & payments": 0.1, "Health info": 0.1,
                       "Streaming & video": 0.15, "Shopping": 0.1, "News": 0.1, "Cooking": 0.1},
}


# When each persona's person is online, so a persona decides when as well as what. Each new session draws its busy
# evening hour, how strong the day/night swing is and how many visits a sitting usually has from these ranges (never one
# fixed value: see pacing.ShapingProfile). Hours past 24 are after midnight (25.5 = 1:30 AM).
PERSONA_RHYTHM: dict[str, dict[str, tuple[float, float]]] = {
    DEFAULT_PERSONA: {"peak": (18.5, 22.5), "strength": (0.6, 1.0), "sitting": (2.0, 5.5)},    # after work
    RENAISSANCE_MAN: {"peak": (20.0, 23.5), "strength": (0.6, 1.0), "sitting": (2.5, 7.0)},   # late evenings, long reads
    "Data scientist": {"peak": (14.0, 22.0), "strength": (0.4, 0.8), "sitting": (3.0, 8.0)},  # work hours, then evenings
    "Developer": {"peak": (15.0, 23.5), "strength": (0.4, 0.8), "sitting": (3.0, 8.0)},
    "Sports fan": {"peak": (19.0, 22.5), "strength": (0.8, 1.0), "sitting": (2.0, 5.0)},      # game nights
    "Student": {"peak": (21.0, 25.5), "strength": (0.6, 1.0), "sitting": (2.0, 6.0)},         # late nights
    "Home cook and gardener": {"peak": (17.0, 20.5), "strength": (0.7, 1.0), "sitting": (2.0, 4.5)},  # before dinner
    "Traveller": {"peak": (18.0, 22.0), "strength": (0.5, 0.9), "sitting": (2.0, 5.0)},
    "Crypto enthusiast": {"peak": (21.0, 26.0), "strength": (0.3, 0.7), "sitting": (2.0, 7.0)},   # markets never close
    "Job seeker": {"peak": (10.0, 15.0), "strength": (0.4, 0.8), "sitting": (3.0, 7.0)},          # daytime searching
    "Gamer": {"peak": (20.0, 26.0), "strength": (0.7, 1.0), "sitting": (3.0, 8.0)},               # late evenings
    "Everyday adult": {"peak": (19.0, 22.0), "strength": (0.6, 1.0), "sitting": (2.0, 5.0)},
}


def persona_rhythm(name: str | None) -> dict | None:
    """The persona's online hours (see PERSONA_RHYTHM), or None for no persona (the general ranges)."""
    return PERSONA_RHYTHM.get(name or "")


class Persona(_ThemeSource):
    """Same interface as Interests (site, query, active), from a fixed weighted theme mix."""

    def __init__(self, rng: random.Random, name: str):
        self.rng, self.name = rng, name
        self.mix = PERSONAS.get(name, {})
        self.categories, self.custom = CATEGORIES, {}

    def active(self) -> list[str]:
        return list(self.mix)

    def _theme(self) -> str:
        return self.rng.choices(list(self.mix), weights=list(self.mix.values()))[0]
