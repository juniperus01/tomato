from gateway.providers import available_provider_names

def test_chaos_provider_names_are_exposed():
 assert {'groq','gemini','mock'} <= set(available_provider_names())
