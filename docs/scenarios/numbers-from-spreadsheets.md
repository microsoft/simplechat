---
layout: page
title: "Get numbers out of spreadsheets"
description: "Ask for totals, matches, and comparisons across your Excel and CSV files, and get exact figures calculated from every row, not estimated from a sample."
permalink: /scenarios/numbers-from-spreadsheets/
nav_section: scenarios
map:
  stages:
    - title: An admin turns on
      nodes:
        - { icon: bi-quote, title: "Enhanced Citations", text: "Also turns on spreadsheet calculation", who: admin }
        - { icon: bi-diagram-3, title: "Chat Orchestration", text: "For work across several files", who: admin, optional: true }
    - title: You choose
      nodes:
        - { icon: bi-file-earmark-spreadsheet, title: "Excel or CSV files", text: "In a workspace, or uploaded in chat", who: user }
    - title: SimpleChat works out
      nodes:
        - { icon: bi-calculator, title: "Calculations over every row", text: "Matches, totals, groupings" }
    - title: You get
      nodes:
        - { icon: bi-table, title: "Figures with their sources", text: "And a file to download when you ask", who: user }
---

## What you end up with

You ask about the numbers in your spreadsheets in plain words: totals, which
rows match, what changed between two versions. SimpleChat calculates the answer
from every row of the file you chose, tells you which sheet and table it used,
and can give you the result as a file.

{% include_relative _map.html %}

## What to set up first

| Who | What |
| --- | --- |
| Admin | Turn on **Enhanced Citations**, which needs a storage account. It also turns on Tabular Processing, the action that calculates over spreadsheet rows. See [Chat settings]({{ '/admin/chat/' | relative_url }}). |
| Admin | For questions that match or combine several files, turn on **Enable Chat Orchestration**. It is off by default. See [Orchestration settings]({{ '/admin/orchestration/' | relative_url }}). Orchestrate, actions, and workflows are off by default, so each organization's admins manage their own rollout. |
| You | Upload the spreadsheets to a workspace, or attach them in chat. |

## Steps

1. Upload your Excel or CSV files and wait for them to finish processing.
2. In chat, choose **Documents** and select the files.
3. For one file, ask your question and name the worksheet and table when the
   workbook has more than one. See [Inspect Excel workbooks]({{ '/guides/inspect-excel-workbooks/' | relative_url }}).
4. For several files, turn on **Orchestrate** and say how the files relate,
   for example "match orders to prices by product code". See
   [Calculate across selected files]({{ '/guides/calculate-across-files/' | relative_url }}).
5. Ask for the result as a file when you need one, such as "give me the matched
   rows as an Excel file". See [Create files with orchestration]({{ '/guides/create-files-with-orchestration/' | relative_url }}).

SimpleChat reads the values saved in a workbook. It doesn't run Excel formulas,
macros, or refreshes, so open and save the workbook in Excel first if its
formulas haven't been calculated.

## Prompts to try

> What did we spend on travel in Q3, broken down by department? Use the Costs
> table on the Budget sheet.

> Match these orders to the price list by product code and work out each line's
> total. Show me any orders where the product code isn't on the price list.

> Compare last month's inventory export with this month's. Which items went to
> zero?

> Add up the regional sales files into one table and give me it as an Excel
> file, with a total row at the bottom.

## Related

- [Inspect Excel workbooks]({{ '/guides/inspect-excel-workbooks/' | relative_url }})
- [Calculate across selected files]({{ '/guides/calculate-across-files/' | relative_url }})
- [Merge files in chat]({{ '/guides/merge-files/' | relative_url }})
- [Turn a request into a finished file]({{ '/scenarios/finished-file/' | relative_url }})
