## packages

library(rvest)
library(tidyverse)
library(httr)
library(janitor)



url_base <- "https://igr.karnataka.gov.in/page/Revised+Guidelines+Value/en"
page <- read_html(url_base)

rows <- page %>% html_elements("tr")

data <- lapply(rows, function(r) {
  cols <- r %>% html_elements("td")
  if (length(cols) == 0) return(NULL)
  
  # Extract plain text only from the TDs, ignoring button text
  texts <- cols %>%
    html_text(trim = TRUE) %>%
    stringr::str_replace("^View$", "") %>%  # remove isolated "View"
    stringr::str_squish()
  
  links <- cols %>% html_elements("a") %>% html_attr("href")
  
  list(
    no = texts[1] %||% NA,
    district = texts[2] %||% NA,
    office = texts[3] %||% NA,
    gazette_url = links[1] %||% NA,
    corrigendum_url = links[2] %||% NA
  )
})

# Combine and fill district names (for rowspan gaps)
df <- bind_rows(data) %>%
  mutate(
    district = zoo::na.locf(ifelse(district == "" | district == "View", NA, district), na.rm = FALSE),
    office = ifelse(office == "" | office == "View", NA, office)
  )


## clean dataframe

df <- df %>% 
  rename(
    "sro" = "office"
  )

df <- df[-1, ]
df <- df[-(258:273), ]


### bring names

keys <- read.csv("./keys.csv") %>% 
  select(1, 2, 3) %>%
  clean_names() %>%
  rename("sro_name" = "sro") %>% 
  mutate("district_name" = district,
         no = as.character(no)) %>%
  mutate(district_name = na_if(district_name, "")) %>%  # convert blanks to NA
  fill(district_name, .direction = "down")

gv_links <- df %>% 
  left_join(keys, by = "no") %>% 
  select(no, district_name, sro_name, gazette_url, corrigendum_url) %>% 
  mutate(dist_id = as.numeric(factor(district_name))) %>% 
  group_by(dist_id) %>% 
  mutate(sro_id = 1:n()) %>% ungroup()
  

View(gv_links)

write.csv(gv_links, "./gv_links.csv")

######################
## DOWNLOAD GV pdfs ##
######################



library(tidyverse)
library(httr)

# Ensure the pdfs directory exists
if(!dir.exists("pdfs")){
  dir.create("pdfs")
}

# Loop through each row of gv_links
for(i in seq_len(nrow(gv_links))) {
  
  row <- gv_links[i, ]
  
  # 1️⃣ Download gazette_url if available
  if(!is.na(row$gazette_url)) {
    gazette_file <- paste0("pdfs/", row$dist_id, "_", row$sro_id, "_gazette.pdf")
    
    tryCatch({
      download.file(row$gazette_url, destfile = gazette_file, mode = "wb")
      message("Downloaded: ", gazette_file)
    }, error = function(e){
      message("Failed to download: ", gazette_file)
    })
  }
  
  # 2️⃣ Download corrigendum_url if available
  if(!is.na(row$corrigendum_url)) {
    corrigendum_file <- paste0("pdfs/", row$dist_id, "_", row$sro_id, "_corrigendum.pdf")
    
    tryCatch({
      download.file(row$corrigendum_url, destfile = corrigendum_file, mode = "wb")
      message("Downloaded: ", corrigendum_file)
    }, error = function(e){
      message("Failed to download: ", corrigendum_file)
    })
  }
}







# Ensure gv_links has columns to track download status
gv_links$gazette_downloaded <- FALSE
gv_links$corrigendum_downloaded <- FALSE

# Check for each row if the files exist
for(i in seq_len(nrow(gv_links))) {
  
  row <- gv_links[i, ]
  
  # Construct expected file paths
  gazette_file <- paste0("pdfs/", row$dist_id, "_", row$sro_id, "_gazette.pdf")
  corrigendum_file <- paste0("pdfs/", row$dist_id, "_", row$sro_id, "_corrigendum.pdf")
  
  # Update download status based on whether the file exists
  gv_links$gazette_downloaded[i] <- file.exists(gazette_file)
  gv_links$corrigendum_downloaded[i] <- file.exists(corrigendum_file)
}

# View the updated dataframe
gv_links <- gv_links %>% filter(gazette_downloaded == FALSE) %>% 
  mutate(gazette_url = URLencode(gazette_url))























