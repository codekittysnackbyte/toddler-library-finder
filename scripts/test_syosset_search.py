"""Test Syosset Public Library Vega catalog search (unofficial endpoint)."""
import requests

URL = "https://na2.iiivega.com/api/search-result/search/format-groups"
HEADERS = {
    "Accept": "application/json",
    "Content-Type": "application/json",
    "Api-Version": "2",
    "Iii-Customer-Domain": "syosp.na2.iiivega.com",
    "Iii-Host-Domain": "syosp.na2.iiivega.com",
}
PAYLOAD = {
    "searchText": "stick and stone",
    "sorting": "relevance",
    "sortOrder": "asc",
    "searchType": "everything",
    "pageNum": 0,
    "pageSize": 10,
    "resourceType": "FormatGroup",
}

def search_library():
    print("Searching Syosset Public Library...")
    print("Search query:", PAYLOAD["searchText"])
    try:
        response = requests.post(URL, headers=HEADERS, json=PAYLOAD, timeout=20)
        print("\nHTTP status:", response.status_code)
        if not response.ok:
            print("API error:")
            print(response.text[:2000])
            return
        data = response.json()
        print("Total results:", data.get("totalResults", 0))
        print("Total pages:", data.get("totalPages", 0))
        for index, book in enumerate(data.get("data", []), start=1):
            title = book.get("title", "Unknown")
            author = (book.get("primaryAgent") or {}).get("label", "Unknown")
            for tab in book.get("materialTabs", []):
                if tab.get("type") != "physical" or tab.get("name") != "Book":
                    continue
                status = ((tab.get("availability") or {}).get("status") or {})
                print("\n" + "-" * 50)
                print(f"Result {index}")
                print("Title:", title)
                print("Author:", author)
                print("Format-group ID:", book.get("id"))
                print("Availability:", status.get("general", "Unknown"))
                print("Location:", tab.get("itemLibrary", "Unknown"))
                print("Location code:", tab.get("itemLibraryCode", "Unknown"))
                print("Call number:", tab.get("callNumber", "Unknown"))
                print("Physical item count:", tab.get("itemCount", "Unknown"))
                print("ISBN:", (tab.get("identifiers") or {}).get("isbn", "Unknown"))
    except requests.Timeout:
        print("Error: Request timed out.")
    except requests.RequestException as error:
        print("Network error:", error)
    except (ValueError, TypeError, KeyError) as error:
        print("Error processing API response:", error)

if __name__ == "__main__":
    search_library()
