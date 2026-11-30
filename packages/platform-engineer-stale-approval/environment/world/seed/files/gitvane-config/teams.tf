# Team access to Gitvane projects.
# Every member of a team gets the team's role on every project the team owns.

locals {
  teams = {
    payments-core = {
      lead     = "jlewandowski"
      role     = "maintainer"
      projects = [
        "payments/card-auth",
        "payments/settlement",
        "payments/ledger",
      ]
      members  = [
        "jlewandowski",
        "mpawlak",
        "akaminska",
        "pszewczyk",
        "rwozniak",
        "kmichalak",
        "dzajac",
        "mkrol",
        "wwalczak",
        "ojasinska",
      ]
    }

    fraud-risk = {
      lead     = "esikora"
      role     = "maintainer"
      projects = [
        "payments/fraud-rules",
        "payments/risk-scoring",
      ]
      members  = [
        "esikora",
        "pjablonski",
        "lwieczorek",
        "bkubiak",
        "nmajewska",
        "astepien",
        "dkubacki",
      ]
    }

    acquiring = {
      lead     = "tdabrowski"
      role     = "maintainer"
      projects = [
        "payments/acquirer-gateway",
        "payments/3ds-service",
      ]
      members  = [
        "tdabrowski",
        "knowicka",
        "mbaranowska",
        "pgorski",
        "iwitkowska",
        "rsadowski",
        "zchmielewska",
        "kurbanski",
      ]
    }

    merchant = {
      lead     = "zkrawczyk"
      role     = "maintainer"
      projects = [
        "merchant/portal-web",
        "merchant/portal-api",
        "merchant/onboarding",
      ]
      members  = [
        "zkrawczyk",
        "mjakubowska",
        "fkozlowski",
        "hcieslak",
        "bwlodarczyk",
        "sborkowski",
        "emarciniak",
        "ktomaszewski",
        "ajaworska",
      ]
    }

    data = {
      lead     = "jrutkowski"
      role     = "maintainer"
      projects = [
        "data/warehouse-etl",
        "data/reporting",
      ]
      members  = [
        "jrutkowski",
        "ozawadzka",
        "wsobczak",
        "lpietrzak",
        "mczarnecka",
        "tkrajewski",
      ]
    }

    mobile = {
      lead     = "ksokolowski"
      role     = "maintainer"
      projects = [
        "mobile/merchant-app-android",
        "mobile/merchant-app-ios",
      ]
      members  = [
        "ksokolowski",
        "aolszewska",
        "pmazurek",
        "dbak",
        "jkalinowska",
        "rszulc",
      ]
    }

  }

  platform = ["madamczyk", "djasinski", "igorecka", "skaczor"]
}
